import re
import asyncio
import html
import logging
import sqlite3
import time
import os

from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ChatMemberHandler, CallbackQueryHandler, CommandHandler
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (
    ContextTypes,
    MessageHandler,
    filters,
)

from database import connect, setting_enabled, add_log, get_setting, record_group_member_event, save_group, remove_group, save_user
from config import OWNER_ID

logger = logging.getLogger(__name__)

TIMEZONE = ZoneInfo("Asia/Yangon")


# Advertisement keywords
AD_KEYWORDS = [
    "ကြော်ငြာ",
    "ဝယ်ယူရန်",
    "အရောင်း",
    "ရောင်းချ",
    "ဈေးရောင်း",
    "အထူးလျှော့စျေး",
    "discount",
    "promotion",
    "advertisement",
    "buy now",
    "join now",
    "join :)",
    "subscribe",
    "special offer",
    "limited offer",
    "earn money",
    "ဖိတ်ခေါ်",
    "လာရောက်",
    "လူတောင်းပွဲ",
    "မြှားပစ်ပွဲ",
    "လူတောင်း",
    "girl friend",
    "boy friend",
    "girlfriend",
    "boyfriend",
    "game partner",
    "best friend",
    "couple",
    "group မှ",
    "အခုပဲလာခဲ့",
    "လာခဲ့တော့",
]

LINK_PATTERN = re.compile(
    r"(https?://|www\.|t\.me/|telegram\.me/)",
    re.IGNORECASE
)


def get_message_links(message):
    """Get normal URLs and hidden Telegram hyperlinks."""

    links = []

    text = message.text or message.caption or ""

    if text:
        links.extend(LINK_PATTERN.findall(text))

    entities = (
        list(message.entities or [])
        + list(message.caption_entities or [])
    )

    for entity in entities:
        if entity.type == "text_link" and entity.url:
            links.append(entity.url)

        elif entity.type == "url":
            links.append(
                text[entity.offset:entity.offset + entity.length]
            )

    return links


def is_advertisement(message):
    text = (message.text or message.caption or "").casefold()

    if not text:
        return False

    links = get_message_links(message)

    if not links:
        return False

    has_keyword = any(
        word.casefold() in text
        for word in AD_KEYWORDS
    )

    # Repeated links are a strong advertisement signal.
    repeated_links = len(links) >= 2

    # Telegram invite links are commonly used for group promotions.
    has_invite_link = any(
        "t.me/+" in str(link).lower()
        or "joinchat/" in str(link).lower()
        for link in links
    )

    return has_keyword or repeated_links or has_invite_link



# ---------------- SELECTED BOT FILTER ----------------

def ensure_bot_filter_tables():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_bot_filters (
                chat_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                added_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (chat_id, username)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_bot_filter_settings (
                chat_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0
            )
        """)


async def bot_filter_is_admin(update, context):
    chat = update.effective_chat
    user = update.effective_user

    if not chat or chat.type not in ("group", "supergroup"):
        return False
    if user and user.id == OWNER_ID:
        return True
    if not user:
        return False

    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in ("administrator", "creator")
    except Exception:
        logger.exception("BOT FILTER ADMIN CHECK FAILED")
        return False


def normalize_bot_username(value):
    username = value.strip().lstrip("@").lower()
    return username if re.fullmatch(r"[a-z0-9_]{5,32}", username) else None



def get_bot_filter_target(update):
    message = update.effective_message
    if not message:
        return None

    parts = (message.text or "").strip().split(maxsplit=1)

    # Username / @mention
    if len(parts) > 1:
        return normalize_bot_username(parts[1].split()[0])

    # Reply to the target bot's message
    replied = message.reply_to_message
    if replied and replied.from_user:
        target = replied.from_user
        if target.is_bot and target.username:
            return normalize_bot_username(target.username)

    return None


async def botadd_command(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not await bot_filter_is_admin(update, context):
        if message:
            await message.reply_text("Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
        return

    username = get_bot_filter_target(update)
    if not username:
        await message.reply_text(
            "အသုံးပြုပုံ:\n"
            ".bad @BotUsername\n"
            "သို့မဟုတ် Bot ရဲ့စာကို Reply ထောက်ပြီး .bad ရိုက်ပါ။"
        )
        return

    ensure_bot_filter_tables()
    with connect() as db:
        cur = db.execute(
            """INSERT OR IGNORE INTO group_bot_filters
               (chat_id, username, added_by) VALUES (?, ?, ?)""",
            (chat.id, username, update.effective_user.id)
        )

    await message.reply_text(
        f"✅ @{username} ကို Auto Delete စာရင်းထဲ ထည့်ပြီးပါပြီ။"
        if cur.rowcount else f"ℹ️ @{username} ရှိပြီးသားပါ။"
    )


async def botremove_command(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not await bot_filter_is_admin(update, context):
        if message:
            await message.reply_text("Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
        return

    username = get_bot_filter_target(update)
    if not username:
        await message.reply_text(
            "အသုံးပြုပုံ:\n"
            ".bre @BotUsername\n"
            "သို့မဟုတ် Bot ရဲ့စာကို Reply ထောက်ပြီး .bre ရိုက်ပါ။"
        )
        return

    ensure_bot_filter_tables()
    with connect() as db:
        cur = db.execute(
            "DELETE FROM group_bot_filters WHERE chat_id = ? AND username = ?",
            (chat.id, username)
        )

    await message.reply_text(
        f"✅ @{username} ကို စာရင်းမှ ဖယ်ရှားပြီးပါပြီ။"
        if cur.rowcount else f"ℹ️ @{username} စာရင်းထဲ မရှိပါ။"
    )


async def botlist_command(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not await bot_filter_is_admin(update, context):
        if message:
            await message.reply_text("Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
        return

    ensure_bot_filter_tables()
    with connect() as db:
        rows = db.execute(
            "SELECT username FROM group_bot_filters WHERE chat_id = ? ORDER BY username",
            (chat.id,)
        ).fetchall()

    names = "\n".join(f"• @{r['username']}" for r in rows)
    await message.reply_text(
        "🤖 **BOT AUTO DELETE — ALWAYS ON**\n\n"
        + (names or "Bot စာရင်း မရှိသေးပါ။"),
        parse_mode="Markdown"
    )



async def selected_bot_autodelete(message, chat, user, context):
    if not user or not user.is_bot or not user.username:
        return False

    ensure_bot_filter_tables()
    username = user.username.lower()

    with connect() as db:
        found = db.execute(
            "SELECT 1 FROM group_bot_filters WHERE chat_id = ? AND username = ?",
            (chat.id, username)
        ).fetchone()

    if not found:
        return False

    try:
        member = await context.bot.get_chat_member(chat.id, context.bot.id)
        can_delete = (
            member.status == "creator"
            or (
                member.status == "administrator"
                and getattr(member, "can_delete_messages", False)
            )
        )

        if can_delete:
            await message.delete()
            add_log(
                user.id, chat.id,
                "SELECTED_BOT_AUTO_DELETED",
                f"Deleted @{username}"
            )
            logger.info(
                "Selected bot message deleted: @%s in %s",
                username, chat.id
            )
        else:
            logger.warning("NICKY has no delete permission in %s", chat.id)

    except Exception:
        logger.exception("SELECTED BOT AUTO DELETE FAILED: @%s", username)

    return True


async def advertisement_handler(update, context):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or not user:
        return

    if chat.type not in ("group", "supergroup"):
        return

    # Independent selected-bot filter.
    if await selected_bot_autodelete(message, chat, user, context):
        return

    # Existing advertisement filter.
    if not user.is_bot:
        return

    if not setting_enabled("anti_ads"):
        return

    if not is_advertisement(message):
        return

    try:
        # Do not delete messages from administrator bots.
        member = await context.bot.get_chat_member(
            chat.id,
            user.id
        )

        if member.status in ("administrator", "creator"):
            return

        # Check whether this bot can delete messages.
        bot_member = await context.bot.get_chat_member(
            chat.id,
            context.bot.id
        )

        if not getattr(bot_member, "can_delete_messages", False):
            logger.warning("Bot has no Delete Messages permission")
            return

        await message.delete()

        add_log(
            user.id,
            chat.id,
            "BOT_ADVERTISEMENT_DELETED",
            "Bot advertisement with link detected"
        )

        logger.info(
            "Deleted advertisement from bot %s in group %s",
            user.id,
            chat.id
        )

    except Exception:
        logger.exception("Advertisement deletion failed")


async def get_profile_photo(user, context):
    try:
        photos = await context.bot.get_user_profile_photos(
            user_id=user.id,
            limit=1
        )

        logger.info(
            "PROFILE PHOTO CHECK: user=%s count=%s",
            user.id,
            photos.total_count
        )

        if photos.total_count and photos.photos:
            sizes = photos.photos[0]
            if sizes:
                file_id = sizes[-1].file_id
                logger.info("PROFILE PHOTO FOUND: user=%s", user.id)
                return file_id

        logger.info("NO PROFILE PHOTO: user=%s", user.id)

    except Exception:
        logger.exception("PROFILE PHOTO RETRIEVAL FAILED: user=%s", user.id)

    return None





async def send_member_card(context, chat_id, user, event_type, group_title):
    name_raw = user.first_name or "User"
    username_raw = f"@{user.username}" if user.username else "မရှိပါ"
    user_id = str(user.id)
    current_time = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")

    name = html.escape(name_raw)
    username = html.escape(username_raw)
    mention = f'<a href="tg://user?id={user.id}">{name}</a>'

    if event_type == "welcome":
        prefix = "group_welcome"
        default_template = (
            "✨Welcome {mention} ❤️‍🔥\\n\\n"
            "👤 Name: {name}\\n"
            "💬 Username: {username}\\n"
            "🔎 User ID: {user_id}\\n"
            "⏰ Joined: {time}"
        )
    else:
        prefix = "group_goodbye"
        default_template = (
            "❗ Goodbye {mention} ❗❤️‍🔥\\n\\n"
            "👤 Name: {name}\\n"
            "💬 Username: {username}\\n"
            "🔎 User ID: {user_id}\\n"
            "⏰ Left: {time}"
        )

    template = get_setting(
        f"{prefix}_template", default_template
    ) or default_template

    replacements = {
        "{mention}": mention,
        "{name}": name,
        "{username}": username,
        "{user_id}": f"<code>{user_id}</code>",
        "{time}": html.escape(current_time),
    }

    message_text = template
    for key, value in replacements.items():
        message_text = message_text.replace(key, value)

    # Quote ကို Welcome / Goodbye နှစ်မျိုးလုံးမှာ အမြဲထည့်ရန်
    if "<blockquote>" not in message_text:
        message_text = f"<blockquote>{message_text}</blockquote>"

    bot_info = await context.bot.get_me()
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "➕ ADD ME",
            url=f"https://t.me/{bot_info.username}?startgroup=true", style="success"
        ),
        InlineKeyboardButton(
            "❌ CLOSE",
            callback_data="member_card_close", style="danger"
        )
    ]])

    photo = await get_profile_photo(user, context)

    if photo:
        try:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=photo,
                caption=message_text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard
            )
            return
        except Exception:
            logger.exception("PROFILE PHOTO SEND FAILED: user=%s", user.id)

    await context.bot.send_message(
        chat_id=chat_id,
        text=message_text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard
    )

async def member_card_close_callback(update, context):
    query = update.callback_query
    if not query or not query.message:
        return

    chat = query.message.chat

    if chat.type not in ("group", "supergroup"):
        await query.answer("Group ထဲမှာသာ အသုံးပြုနိုင်ပါတယ်။")
        return

    try:
        member = await context.bot.get_chat_member(
            chat.id,
            query.from_user.id
        )

        if member.status not in ("administrator", "creator"):
            await query.answer("⚠️ Admin Only", show_alert=False)
            return

        await query.answer("Message ဖျက်နေပါပြီ။")
        await query.message.delete()

    except Exception:
        logger.exception("MEMBER CARD CLOSE FAILED")
        try:
            await query.answer("Message ဖျက်မရပါ။ Bot ကို Delete Messages ခွင့်ပြုပါ။")
        except Exception:
            pass


async def welcome_handler(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return

    # Welcome ကို Group / Supergroup မှာသာ ပို့ရန်
    if chat.type not in ("group", "supergroup"):
        return

    for member in message.new_chat_members or []:
        if member.is_bot:
            continue

        await send_member_card(
            context,
            chat.id,
            member,
            "welcome",
            chat.title or "Group"
        )


async def goodbye_handler(update, context):
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return

    # Goodbye ကို Group / Supergroup မှာသာ ပို့ရန်
    if chat.type not in ("group", "supergroup"):
        return

    member = message.left_chat_member

    if not member or member.is_bot:
        return

    await send_member_card(
        context,
        chat.id,
        member,
        "goodbye",
        chat.title or "Group"
    )






def is_group_member(member):
    status = member.status

    if status in ("creator", "administrator", "member"):
        return True

    if status == "restricted":
        return bool(getattr(member, "is_member", False))

    return False



ADD_DB = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "database", "add_tracker.db")
)


def init_add_tracker():
    os.makedirs(os.path.dirname(ADD_DB), exist_ok=True)
    with sqlite3.connect(ADD_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS member_adds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                member_id INTEGER NOT NULL,
                member_name TEXT NOT NULL,
                inviter_id INTEGER,
                inviter_name TEXT,
                joined_at REAL NOT NULL
            )
        """)


def save_member_add(chat_id, member, inviter):
    init_add_tracker()

    inviter_id = inviter.id if inviter else None
    inviter_name = inviter.full_name if inviter else None

    with sqlite3.connect(ADD_DB) as conn:
        conn.execute("""
            INSERT INTO member_adds
            (chat_id, member_id, member_name, inviter_id, inviter_name, joined_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            chat_id,
            member.id,
            member.full_name,
            inviter_id,
            inviter_name,
            time.time()
        ))


async def add_report_command(update, context):
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message

    if not chat or not user or not message:
        return

    if chat.type not in ("group", "supergroup"):
        await message.reply_text("ဒီ command ကို Group ထဲမှာသာ အသုံးပြုနိုင်ပါတယ်။")
        return

    # Admin only
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply_text("⚠️ Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
            return
    except Exception:
        await message.reply_text("Admin အခွင့်အရေး စစ်ဆေး၍မရပါ။")
        return

    init_add_tracker()
    cutoff = time.time() - 86400

    with sqlite3.connect(ADD_DB) as conn:
        rows = conn.execute("""
            SELECT inviter_id, inviter_name, COUNT(*)
            FROM member_adds
            WHERE chat_id = ? AND joined_at >= ?
            GROUP BY inviter_id, inviter_name
            ORDER BY COUNT(*) DESC
        """, (chat.id, cutoff)).fetchall()

    total = sum(row[2] for row in rows)
    inviter_count = len(rows)

    lines = [
        "<b>📊 Member Add Report</b>",
        "",
        f"24 hours အတွင်း စုစုပေါင်း member <b>{total}</b> ယောက် ဝင်လာပါသည် — ထည့်သူ <b>{inviter_count}</b> ဦး 🐈‍⬛"
    ]

    for inviter_id, inviter_name, count in rows:
        name = html.escape(inviter_name or ".")
        if inviter_id:
            name = f'<a href="tg://user?id={inviter_id}"><b>{name}</b></a>'
        else:
            name = f"<b>{name}</b>"
        lines.append(f"{name} မှ member <b>({count})</b> ယောက် ထည့်ထားပါသည်")

    if not rows:
        lines.append("<b>လွန်ခဲ့သော ၂၄ နာရီအတွင်း Member အသစ် မဝင်လာသေးပါ။</b>")

    report_text = (
        "<blockquote>"
        + "\n".join(lines)
        + "</blockquote>"
    )

    me = await context.bot.get_me()
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("❌ Close", callback_data="add_report_close", style="danger"),
            InlineKeyboardButton(
                "➕ Add me",
                url=f"https://t.me/{me.username}?startgroup=true", style="success"
            )
        ]
    ])


    await message.reply_text(
        report_text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True
    )


async def add_report_close_callback(update, context):
    query = update.callback_query
    if not query:
        return

    await query.answer()
    try:
        await query.message.delete()
    except Exception:
        pass


async def chat_member_update_handler(update, context):
    member_update = update.chat_member

    if not member_update:
        return

    chat = member_update.chat

    old_member = member_update.old_chat_member
    new_member = member_update.new_chat_member
    user = new_member.user

    # Track only the selected channel; do not send welcome/goodbye cards.
    if chat.type == "channel":
        if (chat.username or "").lower() != "funksato":
            return

        if user.is_bot:
            return

        was_member = is_group_member(old_member)
        now_member = is_group_member(new_member)

        event = None
        if not was_member and now_member:
            event = "join"
        elif was_member and not now_member:
            event = "leave"

        if event:
            record_group_member_event(
                chat.id,
                user.id,
                event,
                datetime.now(TIMEZONE).date().isoformat()
            )
            logger.info(
                "CHANNEL %s: channel=%s user=%s",
                event.upper(), chat.username, user.id
            )
        return

    if chat.type not in ("group", "supergroup"):
        return

    # Notify owner only when THIS BOT becomes a group administrator.
    bot_id = context.bot.id
    old_status = getattr(old_member, "status", "")
    new_status = getattr(new_member, "status", "")

    if (
        user.id == bot_id
        and new_status == "administrator"
        and old_status not in ("administrator", "creator")
    ):
        actor = member_update.from_user

        try:
            if chat.username:
                group_link = f"https://t.me/{chat.username}"
            else:
                invite = await context.bot.create_chat_invite_link(
                    chat_id=chat.id,
                    name="NICKY BOT Group"
                )
                group_link = invite.invite_link

            group_name = html.escape(chat.title or "Unknown Group")
            actor_name = html.escape(
                actor.full_name if actor else "Unknown"
            )

            if actor and actor.username:
                actor_text = f"@{html.escape(actor.username)}"
            elif actor:
                actor_text = (
                    f'<a href="tg://user?id={actor.id}">'
                    f'{actor_name}</a>'
                )
            else:
                actor_text = actor_name

            message_text = (
                "🛡️ <b>NICKY BOT — NEW GROUP ADMIN</b>\n\n"
                f"👥 <b>Group:</b> {group_name}\n"
                f"🆔 <b>Group ID:</b> <code>{chat.id}</code>\n"
                f"👤 <b>Added by:</b> {actor_text}\n"
                "✅ <b>Bot Status:</b> Administrator\n\n"
                f'🔗 <a href="{html.escape(group_link, quote=True)}">'
                "OPEN GROUP</a>"
            )

        except Exception as e:
            logger.exception("Could not prepare group invite link")
            group_name = html.escape(chat.title or "Unknown Group")
            message_text = (
                "🛡️ <b>NICKY BOT — NEW GROUP ADMIN</b>\n\n"
                f"👥 <b>Group:</b> {group_name}\n"
                f"🆔 <b>Group ID:</b> <code>{chat.id}</code>\n"
                "✅ <b>Bot Status:</b> Administrator\n"
                "⚠️ <b>Invite Link:</b> Could not be created.\n"
                f"<code>{html.escape(str(e))}</code>"
            )

        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=message_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True
            )
            logger.info(
                "BOT ADMIN OWNER NOTIFICATION SENT: chat=%s",
                chat.id
            )
        except Exception:
            logger.exception(
                "BOT ADMIN OWNER NOTIFICATION FAILED: chat=%s",
                chat.id
            )

    logger.info(
        "MEMBER UPDATE: user=%s old=%s new=%s",
        user.id,
        old_member.status,
        new_member.status
    )

    if user.is_bot:
        return

    was_member = is_group_member(old_member)
    now_member = is_group_member(new_member)

    if not was_member and now_member:
        save_user(user, private_chat=False)

        record_group_member_event(
            chat.id, user.id, "join",
            __import__("datetime").datetime.now(
                __import__("zoneinfo").ZoneInfo("Asia/Yangon")
            ).date().isoformat()
        )
        logger.info("WELCOME EVENT: %s", user.id)

        # Identify who added this member
        inviter = None
        invite_link = getattr(member_update, "invite_link", None)
        if invite_link:
            inviter = getattr(invite_link, "creator", None)

        actor = member_update.from_user
        if inviter is None and actor and actor.id != user.id:
            inviter = actor

        save_member_add(chat.id, user, inviter)

        await send_member_card(
            context, chat.id, user, "welcome",
            chat.title or "Group"
        )

    elif was_member and not now_member:
        # Auto-ban members who voluntarily leave.
        # Telegram already bans users whose new status is "kicked".
        if old_status not in ("administrator", "creator"):
            if new_status == "left":
                try:
                    await context.bot.ban_chat_member(
                        chat_id=chat.id,
                        user_id=user.id
                    )
                    logger.info(
                        "AUTO BAN SUCCESS: group=%s user=%s",
                        chat.id, user.id
                    )
                except Exception:
                    logger.exception(
                        "AUTO BAN FAILED: group=%s user=%s",
                        chat.id, user.id
                    )
            elif new_status == "kicked":
                logger.info(
                    "USER ALREADY BANNED BY KICK: group=%s user=%s",
                    chat.id, user.id
                )

        record_group_member_event(
            chat.id, user.id, "leave",
            __import__("datetime").datetime.now(
                __import__("zoneinfo").ZoneInfo("Asia/Yangon")
            ).date().isoformat()
        )
        logger.info("GOODBYE EVENT: %s", user.id)
        await send_member_card(
            context, chat.id, user, "goodbye",
            chat.title or "Group"
        )



async def bot_admin_my_chat_member_handler(update, context):
    member_update = update.my_chat_member
    if not member_update:
        return

    chat = member_update.chat
    if chat.type not in ("group", "supergroup"):
        return

    old_member = member_update.old_chat_member
    new_member = member_update.new_chat_member

    bot_id = context.bot.id
    if new_member.user.id != bot_id:
        return

    old_status = old_member.status
    new_status = new_member.status

    # Bot Group ထဲရှိနေသရွေ့ Register လုပ်မယ်။
    is_member = (
        new_status in ("member", "administrator", "creator")
        or (
            new_status == "restricted"
            and getattr(new_member, "is_member", False)
        )
    )

    if is_member:
        save_group(chat)
        logger.info("GROUP AUTO REGISTERED: %s (%s)", chat.title, chat.id)
    else:
        remove_group(chat.id)
        logger.info("GROUP REGISTRY REMOVED: %s (%s)", chat.title, chat.id)
        return

    if new_status != "administrator":
        return

    if old_status in ("administrator", "creator"):
        return

    actor = member_update.from_user
    group_name = html.escape(chat.title or "Unknown Group")
    now = datetime.now(TIMEZONE).strftime("%d-%m-%Y | %I:%M:%S %p")

    if actor:
        actor_name = html.escape(actor.full_name)
        actor_text = (
            f'<a href="tg://user?id={actor.id}">{actor_name}</a>'
        )
        actor_username = (
            f"@{html.escape(actor.username)}"
            if actor.username else "မရှိပါ"
        )
        actor_id = str(actor.id)
    else:
        actor_text = "Unknown"
        actor_username = "မသိရှိပါ"
        actor_id = "မသိရှိပါ"

    group_link = None

    if chat.username:
        group_link = f"https://t.me/{chat.username}"
    else:
        try:
            invite = await context.bot.create_chat_invite_link(
                chat_id=chat.id,
                name="NICKY BOT Group"
            )
            group_link = invite.invite_link
        except Exception:
            logger.exception(
                "Could not create invite link for group %s", chat.id
            )

    link_text = (
        f'<a href="{html.escape(group_link, quote=True)}">'
        "OPEN GROUP</a>"
        if group_link else "⚠️ Invite Link မရရှိပါ"
    )

    message_text = (
        "🛡️ <b>NICKY BOT — BOT ADMIN ADDED</b>\n\n"
        f"👤 <b>Added By:</b> {actor_text}\n"
        f"🔖 <b>Username:</b> {actor_username}\n"
        f"🆔 <b>Admin ID:</b> <code>{actor_id}</code>\n\n"
        f"🏷 <b>Group Name:</b> {group_name}\n"
        f"🆔 <b>Group ID:</b> <code>{chat.id}</code>\n"
        f"🔗 <b>Invite Link:</b> {link_text}\n"
        f"🕒 <b>Time:</b> {now}\n\n"
        "✅ <b>Bot Status:</b> Administrator"
    )

    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=message_text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
        logger.info(
            "BOT ADMIN NOTIFICATION SENT: group=%s actor=%s",
            chat.id, actor_id
        )
    except Exception:
        logger.exception(
            "BOT ADMIN NOTIFICATION FAILED: group=%s", chat.id
        )


def register_protection_handlers(app):
    app.add_handler(
        CallbackQueryHandler(
            member_card_close_callback,
            pattern=r"^member_card_close$"
        ),
        group=2
    )

    # Advertisement detection
    app.add_handler(
        MessageHandler(filters.ALL, advertisement_handler),
        group=1
    )

    # Bot becomes group administrator
    app.add_handler(
        ChatMemberHandler(
            bot_admin_my_chat_member_handler,
            ChatMemberHandler.MY_CHAT_MEMBER
        ),
        group=2
    )

    # Telegram Chat Member Updates
    app.add_handler(
        ChatMemberHandler(
            chat_member_update_handler,
            ChatMemberHandler.CHAT_MEMBER
        ),
        group=2
    )

    app.add_handler(
        MessageHandler(filters.Regex(r"(?i)^\.bad(?:\s|$)"), botadd_command),
        group=2
    )
    app.add_handler(
        MessageHandler(filters.Regex(r"(?i)^\.bre(?:\s|$)"), botremove_command),
        group=2
    )
    app.add_handler(
        MessageHandler(filters.Regex(r"(?i)^\.bl(?:\s|$)"), botlist_command),
        group=2
    )

    app.add_handler(
        CommandHandler("add", add_report_command),
        group=2
    )

    app.add_handler(
        CallbackQueryHandler(
            add_report_close_callback,
            pattern=r"^add_report_close$"
        ),
        group=2
    )
