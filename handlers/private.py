import html
import json
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import (
    MessageEntity,
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ChatType
from telegram.ext import (
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler,
)

from database import save_user, connect, get_setting


# ==================================
# CHANNEL SETTINGS - EDIT THESE TWO
# ==================================

CHANNEL_ID = "@funksato"
CHANNEL_URL = "https://t.me/funksato"
LOG_CHANNEL_ID = "@funkcheck"


def get_time():
    return datetime.now(
        ZoneInfo("Asia/Yangon")
    ).strftime("%d-%m-%Y | %I:%M:%S %p")


def get_user_info(user):
    first_name = html.escape(user.first_name or "Unknown")
    mention = (
        f'<a href="tg://user?id={user.id}">'
        f'{first_name}</a>'
    )

    username = (
        f"@{html.escape(user.username)}"
        if user.username else "မရှိပါ"
    )

    return (
        "<blockquote>"
        "<b>🌹 NICKY BOT</b>\n\n"
        "<b>👤 USER INFORMATION</b>\n\n"
        f"<b>💬 Mention:</b> {mention}\n"
        f"<b>🔖 Username:</b> {username}\n"
        f"<b>🆔 ID:</b> <code>{user.id}</code>\n"
        f"<b>🕒 Time:</b> {get_time()}"
        "</blockquote>"
    )





async def send_custom_welcome(
    context,
    chat_id,
    reply_to_message_id=None,
    user=None
):
    bot = await context.bot.get_me()
    add_url = f"https://t.me/{bot.username}?startgroup=true"

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👑 Owner", url="https://t.me/Fkofficial1", style="primary"),
            InlineKeyboardButton("📢 Channel", url="https://t.me/funksato", style="primary")
        ],
        [
            InlineKeyboardButton("➕ ADD ME", url=add_url, style="success")
        ],
        [
            InlineKeyboardButton("📖 HELP", callback_data="help:all", style="primary")
        ]
    ])

    with connect() as db:
        rows = db.execute(
            "SELECT name, value FROM settings WHERE name IN (?, ?, ?, ?)",
            (
                "welcome_chat_id",
                "welcome_message_id",
                "welcome_html",
                "welcome_kind"
            )
        ).fetchall()

    settings = {row["name"]: row["value"] for row in rows}
    source_chat_id = settings.get("welcome_chat_id")
    source_message_id = settings.get("welcome_message_id")
    welcome_html = settings.get("welcome_html", "")
    welcome_kind = settings.get("welcome_kind", "media")

    if source_chat_id and source_message_id:
        try:
            copied = await context.bot.copy_message(
                chat_id=chat_id,
                from_chat_id=int(source_chat_id),
                message_id=int(source_message_id),
                reply_to_message_id=reply_to_message_id,
                reply_markup=keyboard
            )

            if user and welcome_html and welcome_kind in ("text", "caption"):
                first_name = html.escape(user.first_name or "Unknown", quote=True)
                full_name = html.escape(
                    " ".join(filter(None, [user.first_name, user.last_name])) or "Unknown",
                    quote=True
                )
                mention = (
                    f'<a href="tg://user?id={user.id}">{first_name}</a>'
                )
                username = (
                    "@" + html.escape(user.username, quote=True)
                    if user.username else "မရှိပါ"
                )

                replacements = {
                    "{mention}": mention,
                    "{name}": full_name,
                    "{username}": username,
                    "{user_id}": str(user.id),
                    "{joined_time}": get_time(),
                }

                edited_html = welcome_html
                for key, value in replacements.items():
                    edited_html = edited_html.replace(key, value)

                if welcome_kind == "text":
                    await context.bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=copied.message_id,
                        text=edited_html,
                        parse_mode="HTML",
                        reply_markup=keyboard
                    )
                else:
                    await context.bot.edit_message_caption(
                        chat_id=chat_id,
                        message_id=copied.message_id,
                        caption=edited_html,
                        parse_mode="HTML",
                        reply_markup=keyboard
                    )

            return

        except Exception as e:
            print(f"ORIGINAL WELCOME COPY/EDIT ERROR: {e}")

    if user:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=get_user_info(user),
                parse_mode="HTML",
                reply_to_message_id=reply_to_message_id,
                reply_markup=keyboard
            )
            return
        except Exception as e:
            print(f"DEFAULT WELCOME SEND ERROR: {e}")

    print("WELCOME MESSAGE မပို့နိုင်ပါ။")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not message or not user or not chat:
        return

    context.user_data["nicky_start_message_id"] = message.message_id
    context.user_data["nicky_start_chat_id"] = chat.id

    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        save_user(user, private_chat=False)
        await send_custom_welcome(
            context,
            chat.id,
            reply_to_message_id=message.message_id,
            user=user
        )
        return

    if chat.type != ChatType.PRIVATE:
        return

    # Clean Settings Deep Link ကို ပုံမှန် Start Flow မှ ခွဲထုတ်ရန်
    if context.args and context.args[0].startswith("clean_"):
        return

    from handlers.admin_permissions import handle_permission_start

    if await handle_permission_start(update, context):
        return

    save_user(user, private_chat=True)
    context.user_data["nicky_start_message_id"] = message.message_id

    # Send START USER LOG to @funkcheck
    try:
        first_name = html.escape(user.first_name or "Unknown")
        last_name = html.escape(user.last_name or "")
        username = (
            f"@{html.escape(user.username)}"
            if user.username else "မရှိပါ"
        )

        mention_name = (
            f'<a href="tg://user?id={user.id}">'
            f'{first_name} {last_name}</a>'
        )

        log_text = (
            "<blockquote>"
            "🚀 <b>NEW BOT START</b>\n\n"
            f"👤 Name: {mention_name}\n"
            f"🔗 Username: {username}\n"
            f"🆔 User ID: <code>{user.id}</code>\n"
            f"🕒 Time: {get_time()}"
            "</blockquote>"
        )

        await context.bot.send_message(
            chat_id=LOG_CHANNEL_ID,
            text=log_text,
            parse_mode="HTML"
        )
    except Exception as e:
        print(f"START LOG ERROR: {e}")

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "📢 JOIN CHANNEL",
                url=CHANNEL_URL,
                style="success",
            )
        ],
        [
            InlineKeyboardButton(
                "✅ စစ်ဆေးမည်",
                callback_data="check_channel_join",
                style="primary",
            )
        ]
    ])

    source_chat_id = get_setting("join_start_chat_id")
    source_message_id = get_setting("join_start_message_id")

    if source_chat_id and source_message_id:
        try:
            await context.bot.copy_message(
                chat_id=chat.id,
                from_chat_id=int(source_chat_id),
                message_id=int(source_message_id),
                reply_to_message_id=message.message_id,
                reply_markup=keyboard
            )
            return
        except Exception as e:
            print(f"JOIN MESSAGE COPY ERROR: {e}")
            await message.reply_text(
                "🌹 <b>FUNK FRIEND BOT</b>\\n\\n"
                "Bot ကိုအသုံးပြုရန် Official Channel ကို "
                "အရင် Join ပေးပါ။\\n\\n"
                "Join ပြီးပါက စစ်ဆေးမည် Button ကိုနှိပ်ပါ။",
                parse_mode="HTML",
                reply_markup=keyboard
            )
    else:
        await message.reply_text(
            "🌹 <b>FUNK FRIEND BOT</b>\\n\\n"
            "Bot ကိုအသုံးပြုရန် Official Channel ကို "
            "အရင် Join ပေးပါ။\\n\\n"
            "Join ပြီးပါက စစ်ဆေးမည် Button ကိုနှိပ်ပါ။",
            parse_mode="HTML",
            reply_markup=keyboard
        )

async def check_channel_join(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    user = query.from_user

    try:
        member = await context.bot.get_chat_member(
            CHANNEL_ID,
            user.id
        )

        joined = (
            member.status in (
                "member",
                "administrator",
                "creator"
            )
            or (
                member.status == "restricted"
                and getattr(member, "is_member", False)
            )
        )

    except Exception:
        await query.answer(
            "Channel ကို စစ်ဆေးလို့မရပါ။ Bot ကို Channel Admin ပေးထားပါ။",
            show_alert=True
        )
        return

    if not joined:
        await query.answer(
            "Channel ကို အရင် Join ပေးပါ။",
            show_alert=True
        )
        return

    await query.answer("✅ Join အောင်မြင်ပါပြီ။")
    save_user(user, private_chat=True)

    # Delete the Join Check message safely (works with text and media)
    try:
        await query.message.delete()
    except Exception as e:
        print(f"JOIN MESSAGE DELETE ERROR: {e}")

    # Send the Owner-configured Welcome message
    start_message_id = context.user_data.get("nicky_start_message_id")

    await send_custom_welcome(
        context,
        query.message.chat_id,
        reply_to_message_id=start_message_id,
        user=user
    )




def register_private_handlers(app):
    from handlers.admin_permissions import register_admin_permission_handlers
    register_admin_permission_handlers(app)



    app.add_handler(
        CommandHandler("start", start_command)
    )

    app.add_handler(
        CallbackQueryHandler(
            check_channel_join,
            pattern="^check_channel_join$"
        )
    )
