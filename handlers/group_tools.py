import re
import html
import logging
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone

from telegram import (Update, User, ChatPermissions, MessageEntity, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove)

from telegram.ext import (
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)

from config import OWNER_ID
from database import add_log, get_group_activity_stats, get_group_daily_message_stats

logger = logging.getLogger(__name__)

# --------------------------------------------------
# ADMIN CHECK
# --------------------------------------------------

async def is_admin(update, context):
    user = update.effective_user
    chat = update.effective_chat
    message = update.effective_message

    if not chat:
        return False

    if user and user.id == OWNER_ID:
        return True

    if chat.type not in ("group", "supergroup"):
        return False

    # Telegram anonymous admin message sent as this group.
    # Telegram does not reveal the real sender's user ID.
    if (
        message
        and message.sender_chat
        and message.sender_chat.id == chat.id
    ):
        return True

    if not user or user.is_bot:
        return False

    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in ("administrator", "creator")
    except Exception:
        return False


async def check_command(update, context):
    chat = update.effective_chat
    message = update.effective_message

    if not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("Group ထဲမှာသာ အသုံးပြုနိုင်ပါတယ်။")
        return False

    if not await is_admin(update, context):
        await message.reply_text("👑 Admin Only")
        return False

    return True


# --------------------------------------------------
# USER CACHE
# Username lookup works for users the bot has seen.
# --------------------------------------------------

async def cache_user_handler(update, context):
    user = update.effective_user
    chat = update.effective_chat
    message = update.effective_message

    if not chat or chat.type not in ("group", "supergroup"):
        return

    cache = context.application.bot_data.setdefault("user_cache", {})

    # Register new members, including bot accounts.
    if message:
        for new_member in (message.new_chat_members or []):
            if not new_member or not new_member.username:
                continue

            username_key = "@" + new_member.username.casefold()
            cache[str(new_member.id)] = new_member
            cache[username_key] = new_member
            remember_moderation_user(chat.id, new_member)

    if not user:
        return
    cache[str(user.id)] = user

    if user.username:
        cache["@" + user.username.casefold()] = user

    remember_moderation_user(chat.id, user)

    if not message or user.is_bot:
        return

    # Ignore command messages
    if message.text and message.text.startswith("/"):
        return

    # Save profile only (notifications handled by profile_watch.py)
    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_user_profiles (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                username TEXT,
                PRIMARY KEY (chat_id, user_id)
            )
        """)

        db.execute("""
            INSERT INTO group_user_profiles
                (chat_id, user_id, name, username)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                name = excluded.name,
                username = excluded.username
        """, (chat.id, user.id, user.full_name or "မရှိပါ", user.username))

    # Keep existing message history
    history = context.application.bot_data.setdefault(
        "message_history", {}
    )
    chat_history = history.setdefault(str(chat.id), {})
    user_messages = chat_history.setdefault(str(user.id), [])

    if message.message_id not in user_messages:
        user_messages.append(message.message_id)

    if len(user_messages) > 2000:
        del user_messages[:-2000]

# --------------------------------------------------
# TARGET RESOLVER
# Supports reply, ID, @username, text_mention
# --------------------------------------------------

async def resolve_target(update, context, allow_self=False):
    message = update.effective_message
    chat = update.effective_chat
    current_user = update.effective_user

    if not message or not chat:
        return None

    def allowed(user):
        return bool(
            user and (
                allow_self
                or not current_user
                or user.id != current_user.id
            )
        )

    # 1. Reply target
    if message.reply_to_message:
        target = message.reply_to_message.from_user
        if allowed(target):
            remember_moderation_user(chat.id, target)
            return target

    # 2. Text mention / username entity
    entities = list(message.entities or [])
    entities += list(message.caption_entities or [])

    for entity in entities:
        if entity.type == MessageEntity.TEXT_MENTION and entity.user:
            target = entity.user
            remember_moderation_user(chat.id, target)
            if allowed(target):
                return target

        if entity.type == MessageEntity.MENTION:
            try:
                username = message.parse_entity(entity).strip().lstrip("@").casefold()
            except Exception:
                continue

            if username:
                target = get_global_user(username=username)
                if allowed(target):
                    return target

    # 3. Command argument: username or numeric ID
    args = [
        item.strip()
        for item in (context.args or [])
        if not re.fullmatch(r"\d+[mhd]", item, re.IGNORECASE)
    ]

    if not args:
        return None

    value = args[0].strip().rstrip(",.;")
    target = None

    if value.isdigit():
        target_id = int(value)
        target = get_global_user(user_id=target_id)
    elif value.startswith("@"):
        target = get_global_user(username=value)

    if target and allowed(target):
        return target

    # Legacy group database fallback
    if value.startswith("@"):
        target_id = find_moderation_user_id(chat.id, value[1:])
        if target_id:
            target = get_global_user(user_id=target_id)
            if allowed(target):
                return target

    return None


async def target_member(chat_id, target, context):
    try:
        return await context.bot.get_chat_member(chat_id, target.id)
    except Exception:
        return None


async def can_moderate_target(update, context, target):
    chat = update.effective_chat

    if not target:
        return False

    if target.is_bot:
        await update.effective_message.reply_text(
            "Bot account ကို ဒီ command နဲ့ အရေးယူလို့မရပါ။"
        )
        return False

    if target.id == OWNER_ID:
        await update.effective_message.reply_text(
            "Owner ကို အရေးယူလို့မရပါ။"
        )
        return False

    member = await target_member(chat.id, target, context)

    if not member:
        await update.effective_message.reply_text(
            "ဒီ User ကို Group ထဲမှာ ရှာမတွေ့ပါ။"
        )
        return False

    if member.status in ("administrator", "creator"):
        await update.effective_message.reply_text(
            "<blockquote><b>⚠️ Admin များကို Mute ပြုလုပ်၍မရပါ။</b></blockquote>",
            parse_mode="HTML",
        )
        return False

    return True



# --------------------------------------------------
# PROMOTE / DEMOTE
# Supports reply, text mention, user ID and @username
# --------------------------------------------------

async def reply_blockquote(message, text):
    await message.reply_text(
        f"<blockquote>{text}</blockquote>",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


# --------------------------------------------------
# PROMOTE / DEMOTE
# --------------------------------------------------
async def admin_rank_action(update, context, promote=True):
    if not await check_command(update, context):
        return

    message = update.effective_message
    chat = update.effective_chat
    actor = update.effective_user
    is_anonymous_group = (
        chat.type in ("group", "supergroup")
        and message is not None
        and message.sender_chat is not None
        and message.sender_chat.id == chat.id
    )

    target = await resolve_target(update, context)

    if not target:
        command = "/promote" if promote else "/demote"
        await reply_blockquote(
            message,
            f"အသုံးပြုပုံ:\n<code>{command} (Reply)</code>\n"
            f"<code>{command} @username</code>\n"
            f"<code>{command} user_id</code>"
        )
        return

    if target.id in (OWNER_ID, context.bot.id):
        await reply_blockquote(message, "ဒီ Account ကို ပြောင်းလဲလို့မရပါ။")
        return

    member = await target_member(chat.id, target, context)

    if not member or member.status in ("left", "kicked"):
        await reply_blockquote(message, "ဒီ User ကို Group ထဲမှာ ရှာမတွေ့ပါ။")
        return

    if not is_anonymous_group:
        actor_member = await target_member(chat.id, actor, context)

        if not actor or actor.id != OWNER_ID:
            if not actor_member or (
                actor_member.status != "creator"
                and not getattr(actor_member, "can_promote_members", False)
            ):
                await reply_blockquote(
                    message, "❌ Promote Members Permission မရှိပါ။"
                )
                return

    bot_member = await target_member(chat.id, context.bot, context)

    if (
        not bot_member
        or bot_member.status not in ("administrator", "creator")
        or not getattr(bot_member, "can_promote_members", False)
    ):
        await reply_blockquote(
            message, "❌ Bot မှာ Promote Members Permission မရှိပါ။"
        )
        return

    if promote and member.status in ("administrator", "creator"):
        await reply_blockquote(message, "ဒီ User က Admin ဖြစ်ပြီးသားပါ။")
        return

    if not promote and member.status != "administrator":
        await reply_blockquote(message, "ဒီ User က Admin မဟုတ်ပါ။")
        return

    try:
        if promote:
            await context.bot.promote_chat_member(
                chat_id=chat.id,
                user_id=target.id,
                can_delete_messages=True,
                can_restrict_members=True,
                can_pin_messages=True,
                can_invite_users=True,
            )
            action = "👑 PROMOTED SUCCESS"
            emoji = "👑"
        else:
            await context.bot.promote_chat_member(
                chat_id=chat.id,
                user_id=target.id,
                can_change_info=False,
                can_post_messages=False,
                can_edit_messages=False,
                can_delete_messages=False,
                can_invite_users=False,
                can_restrict_members=False,
                can_pin_messages=False,
                can_promote_members=False,
                can_manage_video_chats=False,
                can_manage_topics=False,
                can_manage_chat=False,
                can_manage_direct_messages=False,
            )
            action = "⬇️ DEMOTED SUCCESS"
            emoji = "⬇️"

        name = html.escape(target.full_name or "User")

        if promote:
            bot_info = await context.bot.get_me()
            permission_url = (
                f"https://t.me/{bot_info.username}"
                f"?start=ap_{chat.id}_{target.id}_{actor.id}"
            )

            keyboard = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "⚙️ Permission",
                        url=permission_url, style="primary"
                    ),
                    InlineKeyboardButton(
                        "🗑 Delete",
                        callback_data=f"ap_demote:{chat.id}:{target.id}", style="danger"
                    )
                ]
            ])

            await message.reply_text(
                f'<blockquote>{action}\n'
                f'👤 <a href="tg://user?id={target.id}">{name}</a>'
                f'</blockquote>',
                parse_mode="HTML",
                reply_markup=keyboard
            )
        else:
            await reply_blockquote(
                message,
                f"{action}\n"
                f'👤 <a href="tg://user?id={target.id}">{name}</a>',
            )

    except Exception as e:
        logger.exception("Promote/Demote failed")

        if not promote and "Bot_channels_na" in str(e):
            await reply_blockquote(
                message,
                "<b>❌ ကိုယ်တိုင် Admin ရာထူး ဖြုတ်ပေးပါ။</b>"
            )
        else:
            await reply_blockquote(
                message,
                "<b>❌ လုပ်ဆောင်လို့မရပါ။</b>"
            )


async def promote_command(update, context):
    await admin_rank_action(update, context, promote=True)


async def demote_command(update, context):
    await admin_rank_action(update, context, promote=False)


# --------------------------------------------------
# PIN / UNPIN
# --------------------------------------------------
async def pin_command(update, context):
    if not await check_command(update, context):
        return

    message = update.effective_message
    chat = update.effective_chat
    target_message = message.reply_to_message

    if not target_message:
        await reply_blockquote(
            message,
            "အသုံးပြုပုံ: <code>/pin (Reply)</code>"
        )
        return

    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)

        if (
            bot_member.status not in ("administrator", "creator")
            or (
                bot_member.status != "creator"
                and not getattr(bot_member, "can_pin_messages", False)
            )
        ):
            await reply_blockquote(
                message, "❌ Bot မှာ Pin Messages Permission မရှိပါ။"
            )
            return

        await context.bot.pin_chat_message(
            chat_id=chat.id,
            message_id=target_message.message_id,
            disable_notification=True,
        )

        try:
            await message.delete()
        except Exception:
            pass

    except Exception:
        logger.exception("Pin message failed")
        await reply_blockquote(
            message, "❌ Pin လုပ်လို့မရပါ။ Bot Permission ကို စစ်ပါ။"
        )


async def unpin_command(update, context):
    if not await check_command(update, context):
        return

    message = update.effective_message
    chat = update.effective_chat
    target_message = message.reply_to_message

    if not target_message:
        await reply_blockquote(
            message,
            "အသုံးပြုပုံ: <code>/unpin (Reply)</code>"
        )
        return

    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)

        if (
            bot_member.status not in ("administrator", "creator")
            or (
                bot_member.status != "creator"
                and not getattr(bot_member, "can_pin_messages", False)
            )
        ):
            await reply_blockquote(
                message, "❌ Bot မှာ Pin Messages Permission မရှိပါ။"
            )
            return

        await context.bot.unpin_chat_message(
            chat_id=chat.id,
            message_id=target_message.message_id,
        )

        try:
            await message.delete()
        except Exception:
            pass

    except Exception:
        logger.exception("Unpin message failed")
        await reply_blockquote(
            message, "❌ Unpin လုပ်လို့မရပါ။ Bot Permission ကို စစ်ပါ။"
        )


# --------------------------------------------------
# DURATION
# Examples: 10m, 2h, 1d
# --------------------------------------------------

def parse_duration(context):
    for value in context.args or []:
        match = re.fullmatch(r"(\d+)([mhd])", value, re.IGNORECASE)
        if not match:
            continue

        amount = int(match.group(1))
        unit = match.group(2).lower()

        if amount < 1:
            return None

        seconds = amount * {
            "m": 60,
            "h": 3600,
            "d": 86400,
        }[unit]

        # Telegram temporary restrictions/bans have a practical limit.
        if seconds > 366 * 86400:
            return None

        return datetime.now(timezone.utc) + timedelta(seconds=seconds)

    return None


def format_user(target):
    name = html.escape(target.full_name or "Unknown")
    username = (
        "@" + html.escape(target.username)
        if target.username else "မရှိပါ"
    )
    return name, username



async def moderation_reply(update, text, reply_markup=None):
    message = update.effective_message
    if message:
        await message.reply_text(
            f"<blockquote>{text}</blockquote>",
            parse_mode="HTML",
            reply_markup=reply_markup,
        )


async def my_warn_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    chat = query.message.chat
    if chat.type not in ("group", "supergroup"):
        await query.answer("Group ထဲမှာသာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return

    count = get_warn_count(chat.id, query.from_user.id)
    await query.answer(
        f"⚠️ သင့် Warn အရေအတွက်: {count}/3",
        show_alert=True,
    )

async def delete_user_messages(update, context, target):
    """Delete target's messages recorded by this bot in this group."""
    chat = update.effective_chat
    command_message = update.effective_message
    if not chat or not command_message or not target:
        return

    history = context.application.bot_data.setdefault(
        "message_history", {}
    )
    chat_history = history.setdefault(str(chat.id), {})
    ids = set(chat_history.get(str(target.id), []))

    # Also include the replied-to message if it belongs to the target.
    replied = command_message.reply_to_message
    if replied and replied.from_user and replied.from_user.id == target.id:
        ids.add(replied.message_id)

    for message_id in list(ids):
        try:
            await context.bot.delete_message(
                chat_id=chat.id,
                message_id=message_id,
            )
        except Exception:
            logger.debug(
                "Could not delete tracked message %s",
                message_id,
                exc_info=True,
            )

    chat_history.pop(str(target.id), None)


async def silent_if_needed(update, silent, text):
    if not silent:
        await moderation_reply(update, text)


# --------------------------------------------------
# MUTE / UNMUTE
# --------------------------------------------------

MUTED_PERMISSIONS = ChatPermissions(
    can_send_messages=False,
    can_send_audios=False,
    can_send_documents=False,
    can_send_photos=False,
    can_send_videos=False,
    can_send_video_notes=False,
    can_send_voice_notes=False,
    can_send_polls=False,
    can_send_other_messages=False,
    can_add_web_page_previews=False,
)

OPEN_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
)




async def delete_admin_command(update, context, mode):
    if not (mode.startswith("s") or mode.startswith("d")):
        return

    message = update.effective_message
    if not message:
        return

    try:
        await message.delete()
    except Exception:
        logger.exception("COMMAND DELETE FAILED")


async def mute_action(update, context, mode):
    if not await check_command(update, context):
        return

    await delete_admin_command(update, context, mode)

    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        if not target:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>Reply /mute</code>
<code>/mute @username</code>
<code>/mute USER_ID</code></blockquote>""",

                parse_mode="HTML",

            )
        return

    until = None
    if mode == "tmute":
        until = parse_duration(context)
        if not until:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>/tmute 30m</code>
<code>/tmute 2h</code>
<code>/tmute 1d</code></blockquote>""",

                parse_mode="HTML",

            )
            return

    silent = mode in ("smute", "sdmute")

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            target.id,
            permissions=MUTED_PERMISSIONS,
            until_date=until,
        )
        log_admin_action(update, "MUTE", target, f"Mode: {mode}")

        if mode in ("dmute", "sdmute"):
            await delete_user_messages(update, context, target)

        name, username = format_user(target)
        await silent_if_needed(
            update, silent,
            f"🔇 <b>Mute အောင်မြင်ပါပြီ။</b>\n"
            f"👤 {name}\n💬 {username}\n🆔 <code>{target.id}</code>"
        )

    except Exception:
        logger.exception("MUTE FAILED")
        if not silent:
            await moderation_reply(
                update,
                "Mute မအောင်မြင်ပါ။ Bot ကို Restrict Members ခွင့်ပြုပါ။"
            )


async def unmute_action(update, context):
    if not await check_command(update, context):
        return

    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        if not target:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>Reply /unmute</code>
<code>/unmute @username</code>
<code>/unmute ID</code></blockquote>""",

                parse_mode="HTML",

            )
        return

    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id,
            target.id,
            permissions=OPEN_PERMISSIONS,
        )
        log_admin_action(update, "UNMUTE", target)
        name, username = format_user(target)
        await moderation_reply(
            update,
            f"🔊 <b>Unmute အောင်မြင်ပါပြီ။</b>\n"
            f"👤 {name}\n💬 {username}\n🆔 <code>{target.id}</code>"
        )
    except Exception:
        logger.exception("UNMUTE FAILED")
        await moderation_reply(update, "Unmute မအောင်မြင်ပါ။")


# --------------------------------------------------
# BAN / UNBAN / KICK
# --------------------------------------------------

async def ban_action(update, context, mode):
    if not await check_command(update, context):
        return

    await delete_admin_command(update, context, mode)

    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        if not target:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>Reply /ban</code>
<code>/ban @username</code>
<code>/ban ID</code></blockquote>""",

                parse_mode="HTML",

            )
        return

    until = None
    if mode == "tban":
        until = parse_duration(context)
        if not until:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>/tban 30m</code>
<code>/tban 2h</code>
<code>/tban 1d</code></blockquote>""",

                parse_mode="HTML",

            )
            return

    silent = mode in ("sban", "sdban")

    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id,
            target.id,
            until_date=until,
        )
        log_admin_action(update, "BAN", target, f"Mode: {mode}")

        if mode in ("dban", "sdban"):
            await delete_user_messages(update, context, target)

        name, username = format_user(target)
        await silent_if_needed(
            update, silent,
            f"🚫 <b>Ban အောင်မြင်ပါပြီ။</b>\n"
            f"👤 {name}\n💬 {username}\n🆔 <code>{target.id}</code>"
        )

    except Exception:
        logger.exception("BAN FAILED")
        if not silent:
            await moderation_reply(
                update,
                "Ban မအောင်မြင်ပါ။ Bot ကို Ban Members ခွင့်ပြုပါ။"
            )


async def unban_action(update, context):
    if not await check_command(update, context):
        return

    target = await resolve_target(update, context)
    if not target:
        await reply_blockquote(
            update.effective_message,
            "Unban အသုံးပြုပုံ:\n"
            "<code>Reply /unban</code>\n"
            "<code>/unban @username</code>\n"
            "<code>/unban USER_ID</code>\n\n"
            "အရင်က Bot တွေ့ဖူးတဲ့ Username သို့မဟုတ် User ID ကိုလည်း အသုံးပြုနိုင်ပါတယ်။"
        )
        return

    try:
        await context.bot.unban_chat_member(
            update.effective_chat.id,
            target.id,
            only_if_banned=True,
        )
        log_admin_action(update, "UNBAN", target)
        name, username = format_user(target)
        await moderation_reply(
            update,
            f"✅ <b>Unban အောင်မြင်ပါပြီ။</b>\n"
            f"👤 {name}\n💬 {username}\n🆔 <code>{target.id}</code>"
        )
    except Exception:
        logger.exception("UNBAN FAILED")
        await moderation_reply(update, "Unban မအောင်မြင်ပါ။")


async def kick_action(update, context, mode):
    if not await check_command(update, context):
        return

    await delete_admin_command(update, context, mode)

    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        if not target:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>Reply /kick</code>
<code>/kick @username</code>
<code>/kick ID</code></blockquote>""",

                parse_mode="HTML",

            )
        return

    silent = mode in ("skick", "sdkick")

    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id,
            target.id,
        )
        await context.bot.unban_chat_member(
            update.effective_chat.id,
            target.id,
            only_if_banned=True,
        )
        log_admin_action(update, "KICK", target, f"Mode: {mode}")

        if mode == "sdkick":
            await delete_user_messages(update, context, target)

        name, username = format_user(target)
        await silent_if_needed(
            update, silent,
            f"👢 <b>Kick အောင်မြင်ပါပြီ။</b>\n"
            f"👤 {name}\n💬 {username}\n🆔 <code>{target.id}</code>"
        )

    except Exception:
        logger.exception("KICK FAILED")
        if not silent:
            await moderation_reply(update, "Kick မအောင်မြင်ပါ။")


# --------------------------------------------------
# WARN
# --------------------------------------------------

WARN_DB = Path(__file__).resolve().parents[1] / "data" / "memory.db"

def save_global_user(user):
    if not user:
        return

    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("PRAGMA busy_timeout = 15000")
        db.execute("""
            CREATE TABLE IF NOT EXISTS global_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT NOT NULL DEFAULT '',
                last_name TEXT,
                is_bot INTEGER NOT NULL DEFAULT 0,
                language_code TEXT,
                updated_at TEXT NOT NULL
            )
        """)

        db.execute("""
            INSERT INTO global_users
            (user_id, username, first_name, last_name,
             is_bot, language_code, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                last_name = excluded.last_name,
                is_bot = excluded.is_bot,
                language_code = excluded.language_code,
                updated_at = excluded.updated_at
        """, (
            user.id,
            user.username.casefold() if user.username else None,
            user.first_name or "",
            user.last_name,
            int(user.is_bot),
            getattr(user, "language_code", None),
            datetime.now(timezone.utc).isoformat(),
        ))


def get_global_user(user_id=None, username=None):
    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("PRAGMA busy_timeout = 15000")
        db.execute("""
            CREATE TABLE IF NOT EXISTS global_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT NOT NULL DEFAULT '',
                last_name TEXT,
                is_bot INTEGER NOT NULL DEFAULT 0,
                language_code TEXT,
                updated_at TEXT NOT NULL
            )
        """)

        if user_id is not None:
            row = db.execute("""
                SELECT user_id, username, first_name, last_name,
                       is_bot, language_code
                FROM global_users
                WHERE user_id = ?
            """, (int(user_id),)).fetchone()
        elif username:
            row = db.execute("""
                SELECT user_id, username, first_name, last_name,
                       is_bot, language_code
                FROM global_users
                WHERE username = ?
                ORDER BY updated_at DESC
                LIMIT 1
            """, (username.lstrip("@").casefold(),)).fetchone()
        else:
            return None

    if not row:
        return None

    return User(
        id=row[0],
        first_name=row[2] or "Unknown",
        is_bot=bool(row[4]),
        last_name=row[3],
        username=row[1],
        language_code=row[5],
    )


def remember_moderation_user(chat_id, user):
    if not user:
        return

    save_global_user(user)

    if not user.username:
        return

    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("PRAGMA busy_timeout = 15000")
        db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_usernames (
                chat_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, username)
            )
        """)
        db.execute("""
            DELETE FROM moderation_usernames
            WHERE chat_id = ? AND user_id = ?
              AND username != ?
        """, (chat_id, user.id, user.username.casefold()))

        db.execute("""
            INSERT OR REPLACE INTO moderation_usernames
            (chat_id, username, user_id)
            VALUES (?, ?, ?)
        """, (chat_id, user.username.casefold(), user.id))


def find_moderation_user_id(chat_id, username):
    user = get_global_user(username=username)
    if user:
        return user.id

    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        row = db.execute("""
            SELECT user_id FROM moderation_usernames
            WHERE chat_id = ? AND username = ?
        """, (chat_id, username.casefold())).fetchone()

    return row[0] if row else None


def change_warn_count(chat_id, user_id, amount):
    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warns (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                warn_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)

        db.execute("""
            INSERT OR IGNORE INTO moderation_warns
            (chat_id, user_id, warn_count)
            VALUES (?, ?, 0)
        """, (chat_id, user_id))

        db.execute("""
            UPDATE moderation_warns
            SET warn_count = MAX(0, warn_count + ?)
            WHERE chat_id = ? AND user_id = ?
        """, (amount, chat_id, user_id))

        row = db.execute("""
            SELECT warn_count FROM moderation_warns
            WHERE chat_id = ? AND user_id = ?
        """, (chat_id, user_id)).fetchone()

        count = row[0] if row else 0

        if count == 0:
            db.execute("""
                DELETE FROM moderation_warns
                WHERE chat_id = ? AND user_id = ?
            """, (chat_id, user_id))

        return count


def get_warn_count(chat_id, user_id):
    WARN_DB.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warns (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                warn_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)

        row = db.execute("""
            SELECT warn_count FROM moderation_warns
            WHERE chat_id = ? AND user_id = ?
        """, (chat_id, user_id)).fetchone()

        return row[0] if row else 0






# ===== NICKY ADMIN LOGS / GROUP STATS =====
YANGON_TZ = timezone(timedelta(hours=6, minutes=30))


def log_admin_action(update, action, target=None, details=""):
    chat = update.effective_chat
    actor = update.effective_user
    actor_id = actor.id if actor else 0
    actor_name = actor.full_name if actor else "Anonymous admin"
    target_name = getattr(target, "full_name", "") if target else ""
    target_id = getattr(target, "id", "") if target else ""
    details_text = (
        f"Actor: {actor_name} ({actor_id}) | "
        f"Target: {target_name} ({target_id})"
    )
    if details:
        details_text += f" | {details}"
    add_log(actor_id, chat.id if chat else 0, action, details_text)


def record_warn_history(chat_id, user_id, display_name):
    WARN_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warn_history (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT DEFAULT '',
                total_warns INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        db.execute("""
            INSERT INTO moderation_warn_history
                (chat_id, user_id, display_name, total_warns)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                display_name=excluded.display_name,
                total_warns=total_warns + 1
        """, (chat_id, user_id, display_name or "User"))


def get_group_most_warned(chat_id, limit=10):
    WARN_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(WARN_DB, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_warn_history (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT DEFAULT '',
                total_warns INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        return db.execute("""
            SELECT user_id, display_name, total_warns
            FROM moderation_warn_history
            WHERE chat_id=?
            ORDER BY total_warns DESC, user_id ASC
            LIMIT ?
        """, (chat_id, limit)).fetchall()


async def groupstats_command(update, context):
    chat = update.effective_chat
    message = update.effective_message

    if not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text(
                "ဒီ Command ကို Group ထဲမှာပဲ အသုံးပြုနိုင်ပါတယ်။"
            )
        return

    if not await is_admin(update, context):
        return

    today = datetime.now(YANGON_TZ).date().isoformat()
    stats = get_group_activity_stats(chat.id, today)
    media_stats = get_group_daily_message_stats(chat.id, today)
    warned = get_group_most_warned(chat.id, 10)

    lines = [
        f"📊 <b>{html.escape(chat.title or 'Group')} — ACTIVITY</b>",
        f"📅 {today}",
        "",
        f"🟢 ယနေ့ Join: <b>{stats['joins']}</b>",
        f"🔴 ယနေ့ Leave: <b>{stats['leaves']}</b>",
        "",
        "📨 <b>DAILY MESSAGE STATISTICS</b>",
        f"📊 Total Messages: <code>{media_stats['total_messages']}</code>",
        f"💬 Text: <code>{media_stats['text_messages']}</code>",
        f"😀 Emoji Messages: <code>{media_stats['emoji_messages']}</code>",
        f"📷 Photos: <code>{media_stats['photos']}</code>",
        f"📝 Photo Captions: <code>{media_stats['photo_captions']}</code>",
        f"🎥 Videos: <code>{media_stats['videos']}</code>",
        f"📝 Video Captions: <code>{media_stats['video_captions']}</code>",
        f"🎞 GIFs: <code>{media_stats['gifs']}</code>",
        f"🎭 Stickers: <code>{media_stats['stickers']}</code>",
        f"🎙 Voice: <code>{media_stats['voice']}</code>",
        f"🎵 Audio: <code>{media_stats['audios']}</code>",
        f"📁 Documents: <code>{media_stats['documents']}</code>",
        f"🎬 Video Notes: <code>{media_stats['video_notes']}</code>",
        f"📦 Other: <code>{media_stats['other_messages']}</code>",
        "",
        "🏆 <b>TOP 10 ACTIVE USERS</b>",
    ]

    active = media_stats.get("top_users") or []
    if active:
        for i, row in enumerate(active, 1):
            name = html.escape(str(row["display_name"] or "User"))
            user_id = int(row["user_id"])
            mention = f'<a href="tg://user?id={user_id}">{name}</a>'
            lines.append(
                f"{i}. {mention} — "
                f"<code>{row['total_messages']}</code> messages"
            )
    else:
        lines.append("မှတ်တမ်း မရှိသေးပါ။")
        lines.append("မှတ်တမ်း မရှိသေးပါ။")

    lines.extend(["", "⚠️ <b>MOST WARNED USERS</b>"])
    if warned:
        for i, row in enumerate(warned, 1):
            name = html.escape(str(row["display_name"] or "User"))
            lines.append(
                f"{i}. {name} — <code>{row['total_warns']}</code> warnings"
            )
    else:
        lines.append("Warning မှတ်တမ်း မရှိသေးပါ။")

    await message.reply_text(
        "\n".join(lines)[:4000],
        parse_mode="HTML",
        disable_web_page_preview=True,
    )

# ===== END NICKY ADMIN LOGS / GROUP STATS =====


async def warn_command(update, context):
    if not await check_command(update, context):
        return
    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        return

    chat_id = update.effective_chat.id
    count = change_warn_count(chat_id, target.id, 1)
    record_warn_history(chat_id, target.id, target.full_name)
    log_admin_action(update, "WARN", target, f"Current warnings: {count}")

    if count > 3:
        change_warn_count(chat_id, target.id, 3 - count)
        count = 3

    name, username = format_user(target)
    name = (
        f'<a href="tg://user?id={target.id}">'
        f'{html.escape(target.full_name or "User")}</a>'
    )
    result = f"⚠️ Warning {count}/3"

    keyboard = None

    if count >= 3:
        try:
            until = datetime.now(timezone.utc) + timedelta(seconds=30)
            await context.bot.restrict_chat_member(
                chat_id=chat_id,
                user_id=target.id,
                permissions=MUTED_PERMISSIONS,
                until_date=until,
            )
            log_admin_action(update, "AUTO_MUTE", target, "၃ ကြိမ် Warning ပြည့်")
            result = "🔇 ၃ ကြိမ်ပြည့်လို့ Mute လုပ်ပြီးပါပြီ။"
            change_warn_count(chat_id, target.id, -count)

            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    "🔊 UNMUTE",
                    callback_data=f"clearunmute:{chat_id}:{target.id}", style="success",
                )
            ]])
        except Exception:
            logger.exception("WARNING MUTE FAILED")
            result = "⚠️ ၃ ကြိမ်ပြည့်ပါပြီ။ Mute မအောင်မြင်ပါ။ Bot ကို Restrict Members ခွင့်ပြုပါ။"
    else:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
            "☣️𝐑𝐄𝐌𝐎𝐕𝐄☣️",
            callback_data=f"removewarn:{chat_id}:{target.id}", style="danger",
        )
        ]])

    await moderation_reply(
        update,
        f"⚠️ <b>WARNING</b>\n"
        f"👤 {name}\n"
        f"💬 {username}\n"
        f"🆔 <code>{target.id}</code>\n"
        f"🔢 Warnings: <b>{count}/3</b>\n"
        f"{result}",
        reply_markup=keyboard,
    )

async def unwarn_command(update, context):
    if not await check_command(update, context):
        return

    target = await resolve_target(update, context)
    if not await can_moderate_target(update, context, target):
        if not target:
            await update.effective_message.reply_text(

                """<blockquote>အသုံးပြုပုံ:
<code>Reply /unwarn</code>
<code>/unwarn @username</code>
<code>/unwarn USER_ID</code></blockquote>""",

                parse_mode="HTML",

            )
        return

    count = change_warn_count(
        update.effective_chat.id,
        target.id,
        -1,
    )
    log_admin_action(update, "UNWARN", target, f"Remaining warnings: {count}")

    name, username = format_user(target)

    await moderation_reply(
        update,
        f"✅ <b>UNWARN</b>\n"
        f"👤 {name}\n"
        f"💬 {username}\n"
        f"🆔 <code>{target.id}</code>\n"
        f"🔢 ကျန်ရှိ Warning: <b>{count}/3</b>\n"
        f"ℹ️ "
    )


# --------------------------------------------------
# USER INFO
# --------------------------------------------------

async def info_command(update, context):
    message = update.effective_message
    chat = update.effective_chat
    current_user = update.effective_user

    if not message or not chat:
        return

    is_group = chat.type in ("group", "supergroup")

    # Group: resolve replied-to user or supplied target.
    # Private: show the current user's information by default.
    target = await resolve_target(update, context) if (is_group or context.args) else None

    if not target and not context.args and not message.reply_to_message:
        target = current_user

    if not target:
        await message.reply_text(
            "❌ User ကို ရှာမတွေ့ပါ။ Username သို့မဟုတ် User ID ကို စစ်ဆေးပါ။"
        )
        return

    name, username = format_user(target)

    bot_label = "Yes" if target.is_bot else "No"
    premium = "Yes" if getattr(target, "is_premium", False) else "No"
    language = getattr(target, "language_code", None) or "Unknown"

    mention = f'<a href="tg://user?id={target.id}">{name}</a>'

    info_text = (
        "👤 <b>USER INFORMATION</b>\n\n"
        f"📝 Name: {mention}\n"
        f"💬 Username: {username}\n"
        f"🆔 User ID: <code>{target.id}</code>\n"
        f"🤖 Bot: {bot_label}\n"
        f"⭐ Premium: {premium}\n"
        f"🌐 Language: {html.escape(language)}"
    )

    if is_group:
        member = await target_member(chat.id, target, context)
        status = member.status if member else "Group ထဲတွင် မတွေ့ပါ"
        warn_count = get_warn_count(chat.id, target.id)

        info_text += (
            f"\n👥 Group Status: {html.escape(str(status))}"
            f"\n⚠️ Warnings: {warn_count}/3"
        )

    try:
        photos = await context.bot.get_user_profile_photos(
            user_id=target.id,
            limit=1,
        )

        if photos.total_count > 0 and photos.photos:
            photo = photos.photos[0][-1]
            await message.reply_photo(
                photo=photo.file_id,
                caption=f"<blockquote>{info_text}</blockquote>",
                parse_mode="HTML",
            )
            return
    except Exception:
        logger.exception("INFO PROFILE PHOTO FAILED")

    await message.reply_text(
        f"<blockquote>{info_text}</blockquote>",
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


# MEDIA CLEAR
# --------------------------------------------------


def get_clear_db():
    from paths import DATA_ROOT
    db_path = DATA_ROOT / "database" / "clear_settings.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clear_settings (
                chat_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0
            )
        """)
    return db_path


def set_clear_setting(chat_id, enabled):
    db_path = get_clear_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO clear_settings(chat_id, enabled)
            VALUES (?, ?)
            ON CONFLICT(chat_id)
            DO UPDATE SET enabled=excluded.enabled
        """, (chat_id, int(enabled)))


def get_clear_setting(chat_id):
    db_path = get_clear_db()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT enabled FROM clear_settings WHERE chat_id=?",
            (chat_id,)
        ).fetchone()
    return bool(row[0]) if row else False


CLEAR_FEATURES = {
    "words": "📝 Words",
    "link": "🔗 Link",
    "forward": "↪️ Forward",
    "photo": "🖼 Photo",
    "video": "🎥 Video",
    "animation": "🎞 GIF",
    "document": "📁 Document",
    "sticker": "🎭 Sticker",
    "voice_audio": "🎤 Voice / Audio",
    "video_note": "📹 Video Note",
    "service": "⚙️ Service",
    "notext": "🚫 No Text",
    "antispam": "🛡 Anti Spam",
    "noevents": "🔕 No Events",
    "nobots": "🤖 No Bots",
    "nocontacts": "📞 No Contacts",
    "nolocations": "📍 No Locations",
    "nocommands": "⚙️ No Commands",
    "nohashtags": "#️⃣ No Hashtags",
    "antiflood": "🌊 Anti Flood",
    "profanity": "🤬 Profanity",
}


def get_clear_feature_setting(chat_id, feature):
    db_path = get_clear_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clear_feature_settings (
                chat_id INTEGER NOT NULL,
                feature TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (chat_id, feature)
            )
        """)
        row = conn.execute(
            "SELECT enabled FROM clear_feature_settings "
            "WHERE chat_id=? AND feature=?",
            (chat_id, feature),
        ).fetchone()
    return bool(row[0]) if row else True


def set_clear_feature_setting(chat_id, feature, enabled):
    if feature not in CLEAR_FEATURES:
        return
    db_path = get_clear_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clear_feature_settings (
                chat_id INTEGER NOT NULL,
                feature TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (chat_id, feature)
            )
        """)
        conn.execute("""
            INSERT INTO clear_feature_settings(chat_id, feature, enabled)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id, feature)
            DO UPDATE SET enabled=excluded.enabled
        """, (chat_id, feature, int(enabled)))


def set_clear_all_features(chat_id, enabled):
    for feature in CLEAR_FEATURES:
        set_clear_feature_setting(chat_id, feature, enabled)



def build_clear_panel(chat_id):
    buttons = []

    # GUIDE BUTTON - TOP
    buttons.append([
        InlineKeyboardButton(
            "📖 CONTROL PANEL GUIDE",
            callback_data=f"clear:{chat_id}:guide", style="primary",
        )
    ])

    master = get_clear_setting(chat_id)
    items = [
        ("master", f"🧹 CLEAN {'🟢 ON' if master else '🔴 OFF'}")
    ]

    for feature, label in CLEAR_FEATURES.items():
        enabled = get_clear_feature_setting(chat_id, feature)
        status = "🟢 ON" if enabled else "🔴 OFF"
        items.append((feature, f"{label} {status}"))

    row = []

    for feature, label in items:
        row.append(
            InlineKeyboardButton(
                label,
                callback_data=f"clear:{chat_id}:{feature}",
                style="success" if (get_clear_setting(chat_id) if feature == "master" else get_clear_feature_setting(chat_id, feature)) else "danger",
            )
        )

        if len(row) == 2:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    return InlineKeyboardMarkup(buttons)


def build_clear_guide(chat_id, page=1):
    buttons = []

    if page == 1:
        buttons.append([
            InlineKeyboardButton(
                "🔙 BACK",
                callback_data=f"clear:{chat_id}:back", style="primary",
            ),
            InlineKeyboardButton(
                "NEXT ➡️",
                callback_data=f"clear:{chat_id}:guide2", style="primary",
            ),
        ])

    elif page == 2:
        buttons.append([
            InlineKeyboardButton(
                "⬅️ PREVIOUS",
                callback_data=f"clear:{chat_id}:guide1", style="primary",
            ),
            InlineKeyboardButton(
                "NEXT ➡️",
                callback_data=f"clear:{chat_id}:guide3", style="primary",
            ),
        ])

    else:
        buttons.append([
            InlineKeyboardButton(
                "⬅️ PREVIOUS",
                callback_data=f"clear:{chat_id}:guide2", style="primary",
            ),
            InlineKeyboardButton(
                "🔙 BACK TO PANEL",
                callback_data=f"clear:{chat_id}:back", style="primary",
            ),
        ])

    return InlineKeyboardMarkup(buttons)


def clear_panel_text(chat_id):
    master = "🟢 ON" if get_clear_setting(chat_id) else "🔴 OFF"
    return (
        "⚙️ <b>CLEAN CONTROL PANEL</b>\n\n"
        f"<blockquote>🧹 CLEAN လက်ရှိအခြေအနေ: {master}\n"
        "CLEAN ON ထားလျှင် ဖွင့်ထားသော Clean Feature များ "
        "အတိုင်း Message များကို စစ်ဆေးဖျက်ပေးမည်။\n"
        "NoText ON ထားလျှင် Admin/Owner မဟုတ်သော User များ၏ "
        "Message အားလုံးကို ဖျက်ပေးမည်။</blockquote>"
    )


def clear_guide_text(page=1):
    if page == 1:
        return (
            "📖 <b>CONTROL PANEL GUIDE</b>\n"
            "📄 <b>PAGE 1 / 3</b>\n\n"
            "<blockquote>"
            "🧹 <b>CLEAN</b>\n"
            "🟢 ON — ဖွင့်ထားသော Clean Feature များ အလုပ်လုပ်မည်။\n"
            "🔴 OFF — Clean စနစ်ကို ပိတ်ထားမည်။\n\n"
            "🚫 <b>NOTEXT</b>\n"
            "🟢 ON — Admin/Owner မဟုတ်သော User များ၏ "
            "စာသား၊ Command၊ Sticker၊ Photo၊ Video၊ GIF၊ "
            "Voice၊ Audio၊ Document စသည့် Message အားလုံးကို ဖျက်မည်။\n"
            "🔴 OFF — အားလုံးဖျက်သည့် လုပ်ဆောင်ချက် ပိတ်မည်။\n\n"
            "⚠️ NoText အလုပ်လုပ်ရန် CLEAN ကိုလည်း ON ထားရမည်။"
            "</blockquote>"
        )

    if page == 2:
        return (
            "📖 <b>CONTROL PANEL GUIDE</b>\n"
            "📄 <b>PAGE 2 / 3 — MESSAGE FILTERS</b>\n\n"
            "<blockquote>"
            "📝 <b>Words</b> — သတ်မှတ်ထားသော စကားလုံးများကို စစ်ဆေးဖျက်မည်။\n"
            "🔗 <b>Link</b> — URL နှင့် Text Link များကို ဖျက်မည်။\n"
            "↪️ <b>Forward</b> — Forward လုပ်ထားသော Message များကို ဖျက်မည်။\n\n"
            "🖼 <b>Photo</b> — ဓာတ်ပုံများ\n"
            "🎥 <b>Video</b> — ဗီဒီယိုများ\n"
            "🎞 <b>GIF</b> — GIF / Animation များ\n"
            "📁 <b>Document</b> — File များ\n"
            "🎭 <b>Sticker</b> — Sticker များ\n"
            "🎤 <b>Voice / Audio</b> — အသံဖိုင်များ\n"
            "📹 <b>Video Note</b> — Video Note များ\n"
            "⚙️ <b>Service</b> — Group Service Message များ"
            "</blockquote>"
        )

    return (
        "📖 <b>CONTROL PANEL GUIDE</b>\n"
        "📄 <b>PAGE 3 / 3 — EXTRA FEATURES</b>\n\n"
        "<blockquote>"
        "🤖 <b>No Bots</b>\n"
        "⚙️ <b>No Commands</b>\n"
        "#️⃣ <b>No Hashtags</b>\n"
        "🔗 <b>No Links</b>\n"
        "↪️ <b>No Forwards</b>\n"
        "📞 <b>No Contacts</b>\n"
        "📍 <b>No Locations</b>\n"
        "🌊 <b>Anti Flood</b>\n"
        "🛡 <b>Anti Spam</b>\n"
        "🔕 <b>No Events</b>\n"
        "🤬 <b>Profanity</b>\n\n"
        "ဒီ Feature များကို Panel မှာ ON/OFF ပြောင်းနိုင်သည်။\n"
        "🟢 ON = ဖွင့်ထားသည်\n"
        "🔴 OFF = ပိတ်ထားသည်\n\n"
        "⚠️ Feature တစ်ခုချင်းစီ၏ လုပ်ဆောင်ချက်သည် "
        "သက်ဆိုင်ရာ Handler ရှိမှသာ အလုပ်လုပ်မည်။\n"
        "Bot ကို Group Admin နှင့် Delete Messages Permission "
        "ပေးထားရမည်။"
        "</blockquote>"
    )


async def clear_keyboard_text_handler(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return

    if chat.type not in ("group", "supergroup"):
        return

    import unicodedata

    def clean_label(value):
        value = unicodedata.normalize("NFC", value or "")
        return value.replace("\\ufe0f", "").replace("\\ufe0e", "").strip()

    text = clean_label(message.text)
    logger.warning(
        "CLEAN DEBUG: received text=%r chat_id=%s user_id=%s",
        text, chat.id, update.effective_user.id if update.effective_user else None,
    )
    selected_feature = None

    for feature, label in CLEAR_FEATURES.items():
        if text == clean_label(label):
            selected_feature = feature
            break

    if not selected_feature:
        return

    if not await is_admin(update, context):
        return

    state = not get_clear_feature_setting(chat.id, selected_feature)
    set_clear_feature_setting(chat.id, selected_feature, state)

    try:
        await message.delete()
    except Exception:
        pass

    await message.reply_text(
        clear_panel_text(chat.id),
        reply_markup=build_clear_panel(chat.id),
        parse_mode="HTML",
    )


async def clear_toggle_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    try:
        _, raw_chat_id, feature = query.data.split(":", 2)
        chat_id = int(raw_chat_id)
        user_id = query.from_user.id

        if query.message.chat.type != "private":
            await query.answer(
                "Private Chat မှာသာ Control လုပ်နိုင်ပါတယ်။",
                show_alert=True,
            )
            return

        valid_guide_pages = ("guide", "guide1", "guide2", "guide3")
        if feature not in ("back", "master") and feature not in CLEAR_FEATURES and feature not in valid_guide_pages:
            await query.answer("Invalid feature.", show_alert=True)
            return

        if user_id != OWNER_ID:
            try:
                member = await context.bot.get_chat_member(chat_id, user_id)
                if member.status not in ("administrator", "creator"):
                    await query.answer(
                        "ဒီ Group ရဲ့ Admin သာ Control လုပ်နိုင်ပါတယ်။",
                        show_alert=True,
                    )
                    return
            except Exception:
                await query.answer(
                    "Group Admin ဖြစ်ကြောင်း စစ်ဆေးမရပါ။",
                    show_alert=True,
                )
                return

        if feature in ("guide", "guide1", "guide2", "guide3"):
            page = 1 if feature in ("guide", "guide1") else 2 if feature == "guide2" else 3
            await query.answer()
            await query.edit_message_text(
                clear_guide_text(page),
                reply_markup=build_clear_guide(chat_id, page),
                parse_mode="HTML",
            )
            return

        if feature == "back":
            await query.answer()
            await query.edit_message_text(
                clear_panel_text(chat_id),
                reply_markup=build_clear_panel(chat_id),
                parse_mode="HTML",
            )
            return

        if feature == "master":
            state = not get_clear_setting(chat_id)
            set_clear_setting(chat_id, state)
            label = "CLEAN"
        else:
            state = not get_clear_feature_setting(chat_id, feature)
            set_clear_feature_setting(chat_id, feature, state)
            label = CLEAR_FEATURES[feature]

        await query.answer(f"{label}: {'ON' if state else 'OFF'}")
        await query.edit_message_text(
            clear_panel_text(chat_id),
            reply_markup=build_clear_panel(chat_id),
            parse_mode="HTML",
        )

    except Exception:
        logger.exception("PRIVATE CLEAN CALLBACK FAILED")
        try:
            await query.answer("ပြောင်းလဲမှု မအောင်မြင်ပါ။", show_alert=True)
        except Exception:
            pass

async def clear_on_command(update, context):
    if not await check_command(update, context):
        return

    chat = update.effective_chat
    message = update.effective_message
    user = update.effective_user

    if not chat or chat.type not in ("group", "supergroup"):
        return

    if not user:
        return

    set_clear_setting(chat.id, True)

    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=clear_panel_text(chat.id),
            reply_markup=build_clear_panel(chat.id),
            parse_mode="HTML",
        )
        try:
            await message.delete()
        except Exception:
            pass

    except Exception:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "⚙️ CLEAN SETTINGS",
                url=f"https://t.me/nickyfk_bot?start=clean_{chat.id}", style="primary",
            )
        ]])
        await message.reply_text(
            "⚙️ CLEAN SETTINGS",
            reply_markup=keyboard,
        )


async def clear_off_command(update, context):
    if not await check_command(update, context):
        return

    chat = update.effective_chat
    message = update.effective_message
    user = update.effective_user

    if not chat or chat.type not in ("group", "supergroup"):
        return

    if not user:
        return

    set_clear_setting(chat.id, False)

    try:
        await context.bot.send_message(
            chat_id=user.id,
            text=clear_panel_text(chat.id),
            reply_markup=build_clear_panel(chat.id),
            parse_mode="HTML",
        )
        try:
            await message.delete()
        except Exception:
            pass

    except Exception:
        await message.reply_text(
            "Private Chat မှာ Bot ကို /start အရင်နှိပ်ပြီး "
            "Group ထဲမှာ /clearoff ပြန်ရိုက်ပါ။"
        )

def set_clear_custom_message(kind, message):
    db_path = get_clear_db()

    media_kind = "text"
    file_id = None

    if message.text:
        content = message.text_html or ""
    elif message.caption:
        content = message.caption_html or ""
    else:
        content = ""

    media_types = (
        "photo", "video", "animation", "document",
        "audio", "voice", "video_note", "sticker",
    )

    for attr in media_types:
        media = getattr(message, attr, None)
        if media:
            media_kind = attr
            if attr == "photo":
                file_id = media[-1].file_id
            else:
                file_id = media.file_id
            break

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clear_custom_templates (
                kind TEXT PRIMARY KEY,
                media_kind TEXT NOT NULL,
                content TEXT,
                file_id TEXT
            )
        """)
        conn.execute("""
            INSERT INTO clear_custom_templates
                (kind, media_kind, content, file_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(kind) DO UPDATE SET
                media_kind=excluded.media_kind,
                content=excluded.content,
                file_id=excluded.file_id
        """, (kind, media_kind, content, file_id))


def get_clear_custom_template(kind):
    db_path = get_clear_db()

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clear_custom_templates (
                kind TEXT PRIMARY KEY,
                media_kind TEXT NOT NULL,
                content TEXT,
                file_id TEXT
            )
        """)
        return conn.execute("""
            SELECT media_kind, content, file_id
            FROM clear_custom_templates
            WHERE kind=?
        """, (kind,)).fetchone()


async def setw_command(update, context):
    await set_clear_custom_command(update, context, "warning")


async def setclean_command(update, context):
    await set_clear_custom_command(update, context, "mute")


async def set_clear_custom_command(update, context, kind):
    message = update.effective_message
    user = update.effective_user

    if not user or user.id != OWNER_ID:
        if message:
            await message.reply_text("👑 OWNER ONLY")
        return

    if not message or not message.reply_to_message:
        await message.reply_text(
            "သတ်မှတ်မယ့် Message ကို Reply လုပ်ပြီး Command ပို့ပါ။"
        )
        return

    set_clear_custom_message(kind, message.reply_to_message)

    label = "Warning Message" if kind == "warning" else "Auto Mute Message"
    await message.reply_text(f"✅ {label} Custom သိမ်းပြီးပါပြီ။")


async def send_clear_custom_or_default(
    context,
    chat_id,
    kind,
    fallback_text,
    reply_markup=None,
    variables=None,
):
    template = get_clear_custom_template(kind)
    variables = variables or {}

    if template:
        media_kind, content, file_id = template
        content = content or ""

        for key, value in variables.items():
            if key == "mention":
                replacement = str(value)
            else:
                replacement = html.escape(str(value), quote=True)

            content = content.replace("{" + key + "}", replacement)

        try:
            if media_kind == "text":
                return await context.bot.send_message(
                    chat_id=chat_id,
                    text=content or fallback_text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )

            kwargs = {
                "chat_id": chat_id,
                media_kind: file_id,
                "reply_markup": reply_markup,
            }

            if media_kind not in ("video_note", "sticker") and content:
                kwargs["caption"] = content
                kwargs["parse_mode"] = "HTML"

            send_method = getattr(context.bot, "send_" + media_kind)
            return await send_method(**kwargs)

        except Exception:
            logger.exception("CUSTOM TEMPLATE SEND FAILED: %s", kind)

    fallback = fallback_text
    for key, value in variables.items():
        fallback = fallback.replace(
            "{" + key + "}",
            html.escape(str(value), quote=True),
        )

    return await context.bot.send_message(
        chat_id=chat_id,
        text=fallback,
        parse_mode="HTML",
        reply_markup=reply_markup,
    )


async def del_reply_command(update, context):
    message = update.effective_message
    if not message or not message.reply_to_message:
        return

    if message.chat.type not in ("group", "supergroup"):
        return

    if not await is_admin(update, context):
        return

    try:
        await message.reply_to_message.delete()
        await message.delete()
    except Exception:
        logger.exception("DEL REPLY COMMAND FAILED")


async def clear_media_handler(update, context):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat:
        return

    if chat.type not in ("group", "supergroup"):
        return

    if not get_clear_setting(chat.id):
        return

    # Service messages
    is_clean_service_message = any(
        getattr(message, field, None)
        for field in (
            "pinned_message",
            "new_chat_members",
            "left_chat_member",
            "new_chat_title",
            "new_chat_photo",
            "delete_chat_photo",
            "video_chat_started",
            "video_chat_ended",
            "video_chat_scheduled",
            "video_chat_participants_invited",
            "forum_topic_created",
            "forum_topic_closed",
            "forum_topic_reopened",
            "forum_topic_edited",
            "general_forum_topic_hidden",
            "general_forum_topic_unhidden",
            "write_access_allowed",
            "users_shared",
            "chat_shared",
        )
    )

    if is_clean_service_message:
        if get_clear_feature_setting(chat.id, "service"):
            try:
                bot_member = await context.bot.get_chat_member(
                    chat.id, context.bot.id
                )
                if (
                    bot_member.status == "administrator"
                    and bot_member.can_delete_messages
                ):
                    await message.delete()
            except Exception:
                logger.exception("CLEAR SERVICE MESSAGE DELETE FAILED")
        return

    # Preserve posts automatically forwarded from each group's linked channel.
    # Telegram marks these with is_automatic_forward.
    if getattr(message, "is_automatic_forward", False):
        return

    if not user or user.is_bot or await is_admin(update, context):
        return

    # Hashtag and command filters
    text_for_filter = (message.text or message.caption or "").strip()

    has_hashtag = (
        bool(message.text and any(
            entity.type == "hashtag"
            for entity in (message.entities or ())
        ))
        if get_clear_feature_setting(chat.id, "nohashtags")
        else False
    )

    has_command = (
        bool(message.text and text_for_filter.startswith("/"))
        if get_clear_feature_setting(chat.id, "nocommands")
        else False
    )

    # Words
    text_content = (message.text or message.caption or "").casefold()
    blocked_words = (
        "bio", "ဘိုင်အို", "ဘိုင်",
        "join", "joins", "ဂျိုင်း", "ဂျွိုင်း", "ဂျိုင့်",
        "link", "links", "လင့်",
    )
    matched_word = (
        next((word for word in blocked_words if word in text_content), None)
        if get_clear_feature_setting(chat.id, "words")
        else None
    )

    # Links
    entities = tuple(message.entities or ()) + tuple(message.caption_entities or ())
    has_link = (
        any(entity.type in ("url", "text_link") for entity in entities)
        if get_clear_feature_setting(chat.id, "link")
        else False
    )

    # Forwarded messages
    is_forwarded = (
        bool(
            getattr(message, "forward_origin", None)
            or getattr(message, "forward_from", None)
            or getattr(message, "forward_from_chat", None)
            or getattr(message, "forward_sender_name", None)
        )
        if get_clear_feature_setting(chat.id, "forward")
        else False
    )

    # NoText ON: delete ALL messages from non-admin users.
    # This includes text, commands, stickers, photos, videos,
    # GIFs, voice, audio, documents and messages without text.
    has_no_text = get_clear_feature_setting(chat.id, "notext")

    # Media: each type has its own switch
    has_media = bool(
        (message.photo and get_clear_feature_setting(chat.id, "photo"))
        or (message.video and get_clear_feature_setting(chat.id, "video"))
        or (message.animation and get_clear_feature_setting(chat.id, "animation"))
        or (message.document and get_clear_feature_setting(chat.id, "document"))
        or (message.sticker and get_clear_feature_setting(chat.id, "sticker"))
        or (
            (message.voice or message.audio)
            and get_clear_feature_setting(chat.id, "voice_audio")
        )
        or (message.video_note and get_clear_feature_setting(chat.id, "video_note"))
    )

    if not (
        matched_word or has_link or is_forwarded or has_media
        or has_hashtag or has_command or has_no_text
    ):
        return

    try:
        bot_member = await context.bot.get_chat_member(
            chat.id, context.bot.id
        )

        if (
            bot_member.status != "administrator"
            or not bot_member.can_delete_messages
        ):
            return

        await message.delete()

        # Count a forwarded Telegram album only once.
        media_group_id = getattr(message, "media_group_id", None)

        if is_forwarded and media_group_id:
            now = datetime.now(timezone.utc).timestamp()
            album_cache = context.application.bot_data.setdefault(
                "clear_warned_media_groups", {}
            )

            for key, timestamp in list(album_cache.items()):
                if now - timestamp > 600:
                    album_cache.pop(key, None)

            album_key = (chat.id, user.id, str(media_group_id))

            if album_key in album_cache:
                return

            album_cache[album_key] = now

        # Media-only violations are deleted but do not add warnings.
        if not (matched_word or has_link or is_forwarded):
            if has_hashtag or has_command:
                return
            return

        count = change_warn_count(chat.id, user.id, 1)
        count = min(count, 3)

        name = html.escape(user.full_name or "User")
        username = (
            "@" + html.escape(user.username)
            if user.username else "မရှိပါ"
        )

        reason = (
            "ဘိုင်အို/ဂျိုင်း/လင့်"
            if matched_word else
            "Hyperlink / Link"
            if has_link else
            "Forward"
        )

        if count < 3:
            await send_clear_custom_or_default(
                context,
                chat.id,
                "warning",
                (
                    "⚠️ <b>သတိပေးချက်</b>\\n\\n"
                    f"👤 User: {name}\\n"
                    f"💬 {username}\\n"
                    f"ℹ️ အကြောင်းပြချက်: {reason}\\n"
                    f"🔢 Warning: {count}/3"
                ),
            
            variables={
                "count": count,
                "name": user.full_name or "User",
                "mention": (
                    f'<a href="tg://user?id={user.id}">'
                    f'{html.escape(user.full_name or "User")}</a>'
                ),
                "username": "@" + user.username if user.username else "မရှိပါ",
                "reason": reason,
            },
            )
            return

        # Third warning: mute for 30 seconds
        until = datetime.now(timezone.utc) + timedelta(seconds=30)

        await context.bot.restrict_chat_member(
            chat_id=chat.id,
            user_id=user.id,
            permissions=MUTED_PERMISSIONS,
            until_date=until,
        )

        if context.job_queue is None:
            logger.error("ANTI-CLEAN AUTO UNMUTE: JobQueue is unavailable")
        else:
            context.job_queue.run_once(
                clear_auto_unmute_job,
                when=30,
                data={
                    "chat_id": chat.id,
                    "user_id": user.id,
                },
                name=f"anti_clean_unmute_{chat.id}_{user.id}",
            )

        change_warn_count(chat.id, user.id, -count)

        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "🔊 UNMUTE",
                callback_data=f"clearunmute:{chat.id}:{user.id}", style="success",
            )
        ]])

        await send_clear_custom_or_default(
            context,
            chat.id,
            "mute",
            (
                "⚠️ <b>သတိပေးချက်: ၃ ကြိမ်ပြည့်ပါပြီ။</b>\\n\\n"
                "❌ <b>Auto Mute</b> ❌\\n\\n"
                f"👤 User: {name}\\n"
                f"💬 {username}\\n\\n"
                f"ℹ️ အကြောင်းပြချက်: {reason} ၃ ကြိမ်ပို့ခြင်း\\n"
                "⏱️ ကြာချိန်: 30 စက္ကန့်\\n\\n"
                "⏳ သတ်မှတ်ချိန်ပြည့်ပါက အလိုအလျောက် "
                "Unmute ဖြစ်ပါမည်။"
            ),
            reply_markup=keyboard,
        
            variables={
                "count": count,
                "name": user.full_name or "User",
                "mention": (
                    f'<a href="tg://user?id={user.id}">'
                    f'{html.escape(user.full_name or "User")}</a>'
                ),
                "username": "@" + user.username if user.username else "မရှိပါ",
                "reason": reason,
            },
        )

    except Exception:
        logger.exception("CLEAR AUTO MODERATION FAILED")


async def remove_warn_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    try:
        _, chat_id, user_id = query.data.split(":")
        chat_id = int(chat_id)
        user_id = int(user_id)

        if not await is_admin(update, context):
            await query.answer("👑 Admin / Owner Only", show_alert=True)
            return

        if query.message.chat.id != chat_id:
            await query.answer("Invalid group.", show_alert=True)
            return

        count = get_warn_count(chat_id, user_id)
        if count <= 0:
            await query.answer("ဒီ User မှာ Warn မရှိတော့ပါ။", show_alert=True)
            return

        remaining = change_warn_count(chat_id, user_id, -1)

        try:
            member = await context.bot.get_chat_member(
                chat_id=chat_id,
                user_id=user_id,
            )
            target_name = html.escape(member.user.full_name or "User")
        except Exception:
            target_name = f"User {user_id}"

        admin = query.from_user
        admin_name = html.escape(admin.full_name or "Admin")

        user_mention = (
            f'<a href="tg://user?id={user_id}">{target_name}</a>'
        )
        admin_mention = (
            f'<a href="tg://user?id={admin.id}">{admin_name}</a>'
        )

        await query.answer("✅ Warn ဖယ်ရှားပြီးပါပြီ။")

        await query.edit_message_text(
            "<blockquote>"
            "✅ <b>WARNING REMOVED</b>\n\n"
            f"👤 User: {user_mention}\n"
            f"👑 Removed by: {admin_mention}\n\n"
            "✔️ Warn ၁ ကြိမ် ဖယ်ရှားပေးလိုက်ပါပြီ။"
            "</blockquote>",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    except Exception:
        logger.exception("REMOVE WARN CALLBACK FAILED")
        await query.answer(
            "Warn လျှော့မရပါ။ ထပ်စစ်ဆေးပါ။",
            show_alert=True,
        )


async def clear_auto_unmute_job(context: ContextTypes.DEFAULT_TYPE):
    """Automatically unmute a user after the Anti-Clean timeout."""
    data = context.job.data
    chat_id = data["chat_id"]
    user_id = data["user_id"]

    try:
        await context.bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            permissions=OPEN_PERMISSIONS,
        )
        logger.info(
            "ANTI-CLEAN AUTO UNMUTE SUCCESS: chat=%s user=%s",
            chat_id, user_id
        )
    except Exception:
        logger.exception(
            "ANTI-CLEAN AUTO UNMUTE FAILED: chat=%s user=%s",
            chat_id, user_id
        )


async def clear_unmute_callback(update, context):
    query = update.callback_query
    if not query:
        return

    try:
        _, chat_id, user_id = query.data.split(":")
        chat_id = int(chat_id)
        user_id = int(user_id)

        if not await is_admin(update, context):
            await query.answer(
                "👑 Admin / Owner Only",
                show_alert=True,
            )
            return

        if not query.message or query.message.chat.id != chat_id:
            await query.answer("Invalid group.", show_alert=True)
            return

        await context.bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            permissions=OPEN_PERMISSIONS,
        )

        await query.answer("✅ Unmute အောင်မြင်ပါပြီ။")
        await query.edit_message_reply_markup(reply_markup=None)

    except Exception:
        logger.exception("CLEAR UNMUTE CALLBACK FAILED")
        await query.answer(
            "Unmute မအောင်မြင်ပါ။ Bot Permission စစ်ပါ။",
            show_alert=True,
        )


# REGISTRATION
# --------------------------------------------------

async def mute_command(update, context):
    await mute_action(update, context, "mute")


async def smute_command(update, context):
    await mute_action(update, context, "smute")


async def dmute_command(update, context):
    await mute_action(update, context, "dmute")


async def sdmute_command(update, context):
    await mute_action(update, context, "sdmute")


async def tmute_command(update, context):
    await mute_action(update, context, "tmute")


async def ban_command(update, context):
    await ban_action(update, context, "ban")


async def sban_command(update, context):
    await ban_action(update, context, "sban")


async def dban_command(update, context):
    await ban_action(update, context, "dban")


async def sdban_command(update, context):
    await ban_action(update, context, "sdban")


async def tban_command(update, context):
    await ban_action(update, context, "tban")


async def kick_command(update, context):
    await kick_action(update, context, "kick")


async def skick_command(update, context):
    await kick_action(update, context, "skick")


async def sdkick_command(update, context):
    await kick_action(update, context, "sdkick")






def save_group_message(chat_id, message_type, source_chat_id, source_message_id):
    db_path = Path(__file__).resolve().parent.parent / "database" / "group_custom_messages.db"

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS group_custom_message_refs (
                chat_id INTEGER NOT NULL,
                message_type TEXT NOT NULL,
                source_chat_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, message_type)
            )
        """)
        conn.execute("""
            INSERT INTO group_custom_message_refs
            (chat_id, message_type, source_chat_id, source_message_id)
            VALUES (0, ?, ?, ?)
            ON CONFLICT(chat_id, message_type)
            DO UPDATE SET
                source_chat_id=excluded.source_chat_id,
                source_message_id=excluded.source_message_id
        """, (message_type, source_chat_id, source_message_id))


def get_group_message(chat_id, message_type):
    db_path = Path(__file__).resolve().parent.parent / "database" / "group_custom_messages.db"

    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS group_custom_message_refs (
                chat_id INTEGER NOT NULL,
                message_type TEXT NOT NULL,
                source_chat_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, message_type)
            )
        """)
        row = conn.execute("""
            SELECT source_chat_id, source_message_id
            FROM group_custom_message_refs
            WHERE chat_id=0 AND message_type=?
        """, (message_type,)).fetchone()

    return row


async def set_group_custom_message(update, context, message_type):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or not user:
        return

    if user.id != OWNER_ID:
        await message.reply_text("⛔ Bot Owner သာ Custom Message သတ်မှတ်နိုင်ပါတယ်။")
        return

    if chat.type not in ("group", "supergroup"):
        await message.reply_text("ဒီ Command ကို Group ထဲမှာပဲ သုံးနိုင်ပါတယ်။")
        return

    original = message.reply_to_message

    if not original:
        await message.reply_text(
            "သိမ်းလိုတဲ့ မူရင်း Message ကို Reply ပြန်ပြီး Command ပို့ပါ။"
        )
        return

    save_group_message(
        chat.id,
        message_type,
        original.chat_id,
        original.message_id
    )

    await message.reply_text("✅ မူရင်း Message ကို သိမ်းပြီးပါပြီ။")


async def setclose_command(update, context):
    await set_group_custom_message(update, context, "close")


async def setopen_command(update, context):
    await set_group_custom_message(update, context, "open")


async def group_open_close(update, context):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or chat.type not in ("group", "supergroup"):
        return

    if not user or not await is_admin(update, context):
        return

    command = (message.text or "").strip().lower()

    try:
        await message.delete()
    except Exception:
        pass

    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)

        if bot_member.status != "administrator" or not bot_member.can_restrict_members:
            await message.reply_text("⚠️ Bot ကို Restrict Members permission ပေးထားပါ။")
            return

        if command == ".c":
            permissions = ChatPermissions(
                can_invite_users=True,
                can_send_messages=False,
                can_send_audios=False,
                can_send_documents=False,
                can_send_photos=False,
                can_send_videos=False,
                can_send_video_notes=False,
                can_send_voice_notes=False,
                can_send_polls=False,
                can_send_other_messages=False,
                can_add_web_page_previews=False,
            )
            message_type = "close"

        elif command == ".p":
            permissions = ChatPermissions(
                can_send_messages=True,
                can_send_audios=False,
                can_send_documents=False,
                can_send_photos=True,
                can_send_videos=False,
                can_send_video_notes=False,
                can_send_voice_notes=False,
                can_send_polls=False,
                can_send_other_messages=True,
                can_add_web_page_previews=False,
                can_invite_users=True,
                can_pin_messages=False,
                can_edit_tag=False,
                can_change_info=False,
                can_manage_topics=False,
                can_react_to_messages=True,
            )
            message_type = "open"

        else:
            return

        await context.bot.set_chat_permissions(chat.id, permissions, use_independent_chat_permissions=True)

        saved_message = get_group_message(chat.id, message_type)

        if saved_message:
            source_chat_id, source_message_id = saved_message
            sent_message = await context.bot.copy_message(
                chat_id=chat.id,
                from_chat_id=source_chat_id,
                message_id=source_message_id
            )
        else:
            if message_type == "close":
                default_text = (
                    "<blockquote>🔒 GROUP CLOSED 🔒\\n"
                    "⛔ Group ကို ယာယီပိတ်ထားပါပြီ။</blockquote>"
                )
            else:
                default_text = (
                    "<blockquote>🔓 GROUP OPENED 🔓\\n"
                    "✅ Group ကို ပြန်လည်ဖွင့်လှစ်လိုက်ပါပြီ။</blockquote>"
                )

            sent_message = await context.bot.send_message(
                chat_id=chat.id,
                text=default_text,
                parse_mode="HTML"
            )

        try:
            await context.bot.pin_chat_message(
                chat_id=chat.id,
                message_id=sent_message.message_id,
                disable_notification=True
            )
        except Exception as pin_error:
            print(f"Auto pin failed in {chat.id}: {pin_error}")

    except Exception as e:
        await message.reply_text(
            f"⚠️ Permission ပြောင်းလဲမှု မအောင်မြင်ပါ။ {e}"
        )


def build_group_reply_panel(chat_id):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from database import get_setting

    reply_on = get_setting(f"group_reply:{chat_id}", "1") == "1"
    sticker_on = get_setting(f"group_sticker_reply:{chat_id}", "1") == "1"

    reply_label = "🟢 ON" if reply_on else "🔴 OFF"
    sticker_label = "🟢 ON" if sticker_on else "🔴 OFF"

    keyboard = [
        [InlineKeyboardButton(
            f"💬 Reply — {reply_label}",
            callback_data=f"gset:reply:{chat_id}", style="primary"
        )],
        [InlineKeyboardButton(
            f"🎭 Sticker — {sticker_label}",
            callback_data=f"gset:sticker:{chat_id}", style="primary"
        )],
    ]
    return InlineKeyboardMarkup(keyboard)


async def group_reply_toggle(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return
    if chat.type not in ("group", "supergroup"):
        return
    if not await is_admin(update, context):
        return

    from database import set_setting

    command = (message.text or "").strip().lower()

    if command == ".roff":
        set_setting(f"group_reply:{chat.id}", "0")
        set_setting(f"group_sticker_reply:{chat.id}", "0")
        await message.reply_text(
            "<blockquote>⛔ Reply နှင့် Sticker Reply နှစ်ခုလုံး OFF ဖြစ်သွားပါပြီ။</blockquote>",
            parse_mode="HTML",
        )
        return

    await message.reply_text(
        "<b>𖣔 𝐍𝐈𝐂𝐊𝐘 𝐁𝐎𝐓 𝐒𝐄𝐓𝐓𝐈𝐍𝐆𝐒 𖣔</b>\n"
        "<blockquote>💬 Reply နှင့် 🎭 Sticker စနစ်များကို စိတ်ကြိုက် ဖွင့်ပိတ်နိုင်ပါသည်။</blockquote>",
        reply_markup=build_group_reply_panel(chat.id),
        parse_mode="HTML",
    )


async def group_reply_toggle_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    chat_id = query.message.chat.id
    user = query.from_user

    if query.message.chat.type not in ("group", "supergroup"):
        await query.answer("Group မှာသာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return

    # Ensure the button belongs to the group where it was created.
    try:
        if not await is_admin(update, context):
            await query.answer("Group Admin သာ ပြောင်းလဲနိုင်ပါတယ်။", show_alert=True)
            return
    except Exception:
        await query.answer("Admin စစ်ဆေးမရပါ။", show_alert=True)
        return

    parts = (query.data or "").split(":")
    if len(parts) != 3 or parts[0] != "gset":
        await query.answer()
        return

    kind = parts[1]
    try:
        target_chat_id = int(parts[2])
    except ValueError:
        await query.answer("Setting မှားယွင်းနေပါတယ်။", show_alert=True)
        return

    if target_chat_id != chat_id or kind not in ("reply", "sticker"):
        await query.answer("ဒီ Button ကို ဒီ Group မှာ အသုံးမပြုနိုင်ပါ။", show_alert=True)
        return

    from database import get_setting, set_setting

    key = (
        f"group_reply:{chat_id}"
        if kind == "reply"
        else f"group_sticker_reply:{chat_id}"
    )

    current = get_setting(key, "1") == "1"
    new_value = "0" if current else "1"
    set_setting(key, new_value)

    await query.answer(
        ("Reply " if kind == "reply" else "Sticker Reply ")
        + ("ဖွင့်လိုက်ပါပြီ။" if new_value == "1" else "ပိတ်လိုက်ပါပြီ။")
    )

    await query.edit_message_reply_markup(
        reply_markup=build_group_reply_panel(chat_id)
    )


def build_dashboard_panel(chat_id, bot_username):
    from database import get_setting

    reply_on = get_setting(f"group_reply:{chat_id}", "1") == "1"
    sticker_on = get_setting(f"group_sticker_reply:{chat_id}", "1") == "1"

    keyboard = [
        [InlineKeyboardButton(
            f"💬 Reply — {'🟢 ON' if reply_on else '🔴 OFF'}",
            callback_data=f"dash:reply:{chat_id}", style="success" if reply_on else "danger"
        )],
        [InlineKeyboardButton(
            f"🎭 Sticker Reply — {'🟢 ON' if sticker_on else '🔴 OFF'}",
            callback_data=f"dash:sticker:{chat_id}", style="success" if sticker_on else "danger"
        )],
        [InlineKeyboardButton(
            "🧹 Auto Clean Settings",
            url=f"https://t.me/{bot_username}?start=clean_{chat_id}", style="primary"
        )],
    ]
    return InlineKeyboardMarkup(keyboard)


async def dashboard_command(update, context):
    if not await check_command(update, context):
        return

    chat = update.effective_chat
    me = await context.bot.get_me()

    await update.effective_message.reply_text(
        "<b>𖣔 𝐍𝐈𝐂𝐊𝐘 𝐁𝐎𝐓 — GROUP DASHBOARD 𖣔</b>\n\n"
        "<blockquote>"
        "⚙️ Group Settings ကို ဒီနေရာမှ စီမံနိုင်ပါသည်။\n"
        "💬 Reply နှင့် 🎭 Sticker Reply ကို ON/OFF ပြောင်းနိုင်သည်။\n"
        "🧹 Auto Clean ကို Private Control Panel မှ စီမံနိုင်သည်။"
        "</blockquote>",
        reply_markup=build_dashboard_panel(chat.id, me.username),
        parse_mode="HTML",
    )


async def dashboard_toggle_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    chat = query.message.chat
    if chat.type not in ("group", "supergroup"):
        await query.answer("Group မှာသာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return

    if not await is_admin(update, context):
        await query.answer("Group Admin သာ ပြောင်းလဲနိုင်ပါတယ်။", show_alert=True)
        return

    parts = (query.data or "").split(":")
    if len(parts) != 3 or parts[0] != "dash":
        await query.answer()
        return

    kind = parts[1]
    try:
        target_chat_id = int(parts[2])
    except ValueError:
        await query.answer("Setting မှားယွင်းနေပါတယ်။", show_alert=True)
        return

    if target_chat_id != chat.id or kind not in ("reply", "sticker"):
        await query.answer("ဒီ Button ကို အသုံးမပြုနိုင်ပါ။", show_alert=True)
        return

    from database import get_setting, set_setting

    key = (
        f"group_reply:{chat.id}"
        if kind == "reply"
        else f"group_sticker_reply:{chat.id}"
    )

    current = get_setting(key, "1") == "1"
    new_value = "0" if current else "1"
    set_setting(key, new_value)

    me = await context.bot.get_me()

    await query.answer(
        ("Reply " if kind == "reply" else "Sticker Reply ")
        + ("ON ဖြစ်သွားပါပြီ။" if new_value == "1" else "OFF ဖြစ်သွားပါပြီ။")
    )

    await query.edit_message_reply_markup(
        reply_markup=build_dashboard_panel(chat.id, me.username)
    )


async def clean_private_start(update, context):
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message

    if not chat or chat.type != "private" or not user or not message:
        return
    if not context.args or not context.args[0].startswith("clean_"):
        return

    try:
        group_id = int(context.args[0][6:])
        if user.id != OWNER_ID:
            member = await context.bot.get_chat_member(group_id, user.id)
            if member.status not in ("administrator", "creator"):
                await message.reply_text("ဒီ Group ရဲ့ Admin သာ Control လုပ်နိုင်ပါတယ်။")
                return

        await message.reply_text(
            clear_panel_text(group_id),
            reply_markup=build_clear_panel(group_id),
                parse_mode="HTML",
        )
    except Exception:
        await message.reply_text("Group Admin ဖြစ်ကြောင်း စစ်ဆေးမရပါ။")


def register_group_tools(app):
    app.add_handler(
        CommandHandler("start", clean_private_start),
        group=-10,
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & filters.Regex(r"\.(?:ron|roff)$"),
            group_reply_toggle,
        ),
        group=-4,
    )
    from telegram.ext import CallbackQueryHandler
    app.add_handler(
        CallbackQueryHandler(
            group_reply_toggle_callback,
            pattern=r"^gset:(?:reply|sticker):-?\d+$",
        ),
        group=-4,
    )
    app.add_handler(
        MessageHandler(
            filters.TEXT & filters.Regex(r"^(?:\.del|del|/del(?:@\w+)?|@del)$"),
            del_reply_command,
        ),
        group=-2,
    )

    app.add_handler(
        CallbackQueryHandler(
            clear_unmute_callback,
            pattern=r"^clearunmute:-?\d+:\d+$",
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            remove_warn_callback,
            pattern=r"^removewarn:-?\d+:\d+$",
        )
    )


    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.Regex(r"^\.(?:p|c)$"),
            group_open_close,
        ),
        group=-3,
    )
    app.add_handler(
        CallbackQueryHandler(
            clear_toggle_callback,
            pattern=r"^clear:-?\d+:(?:master|guide|back|[a-z_0-9]+)$",
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            my_warn_callback,
            pattern=r"^mywarn$",
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            dashboard_toggle_callback,
            pattern=r"^dash:(?:reply|sticker):-?\d+$",
        )
    )

    commands = [
        ("gdashboard", dashboard_command),
        ("gstats", groupstats_command),
        ("mute", mute_command),
        ("smute", smute_command),
        ("dmute", dmute_command),
        ("sdmute", sdmute_command),
        ("tmute", tmute_command),
        ("unmute", unmute_action),

        ("ban", ban_command),
        ("sban", sban_command),
        ("dban", dban_command),
        ("sdban", sdban_command),
        ("tban", tban_command),
        ("unban", unban_action),

        ("kick", kick_command),
        ("skick", skick_command),
        ("sdkick", sdkick_command),

        ("warn", warn_command),
        ("unwarn", unwarn_command),
        ("pin", pin_command),
        ("unpin", unpin_command),
        ("promote", promote_command),
        ("demote", demote_command),
        ("info", info_command),

        ("clearon", clear_on_command),
        ("clearoff", clear_off_command),
        ("setw", setw_command),
        ("setclean", setclean_command),
        ("setclose", setclose_command),
        ("setopen", setopen_command),
    ]

    for name, callback in commands:
        app.add_handler(CommandHandler(name, callback))

    # Remember group users so @username can be resolved later.
    app.add_handler(
        MessageHandler(filters.ALL, cache_user_handler),
        group=4,
    )

    app.add_handler(
        MessageHandler(
            filters.ALL,
            clear_media_handler,
        ),
        group=3,
    )


# --------------------------------------------------
