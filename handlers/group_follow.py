import html
import re
import logging
from urllib.parse import urlparse

from telegram import Update
from telegram.ext import (
    ContextTypes,
    CommandHandler,
    ChatMemberHandler,
    TypeHandler,
    ApplicationHandlerStop,
)

from telegram.constants import ChatType
from config import OWNER_ID
from database import connect

logger = logging.getLogger(__name__)


def init_follow_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS blocked_groups (
                chat_id INTEGER PRIMARY KEY,
                title TEXT,
                username TEXT,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def is_owner(update):
    user = update.effective_user
    try:
        return bool(user and int(user.id) == int(OWNER_ID))
    except (TypeError, ValueError):
        return False


def save_block(chat_id, title="", username=""):
    with connect() as db:
        db.execute("""
            INSERT INTO blocked_groups(chat_id, title, username)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title=excluded.title,
                username=excluded.username
        """, (chat_id, title, username))


def remove_block(chat_id):
    with connect() as db:
        cur = db.execute(
            "DELETE FROM blocked_groups WHERE chat_id=?",
            (chat_id,)
        )
        return cur.rowcount > 0


def get_blocked_groups():
    with connect() as db:
        return db.execute("""
            SELECT chat_id, title, username, added_at
            FROM blocked_groups
            ORDER BY added_at DESC
        """).fetchall()


def is_blocked(chat_id):
    with connect() as db:
        return db.execute(
            "SELECT 1 FROM blocked_groups WHERE chat_id=?",
            (chat_id,)
        ).fetchone() is not None


def is_group(chat):
    return chat and chat.type in (
        ChatType.GROUP,
        ChatType.SUPERGROUP,
    )


async def resolve_group(update, context, value=None):
    message = update.effective_message
    chat = update.effective_chat
    value = value.strip() if value else None

    # Numeric Group ID ကို အရင်ဆုံး စစ်ဆေးမည်။
    if value and re.fullmatch(r"-?\d+", value):
        return await context.bot.get_chat(int(value))

    # Group ထဲတွင် Bot ကို ရည်ညွှန်းထားလျှင်
    # လက်ရှိ Group ကိုပဲ Target သတ်မှတ်မည်။
    if is_group(chat):
        bot = await context.bot.get_me()
        bot_username = (bot.username or "").lstrip("@").casefold()

        requested = (value or "").lstrip("@").casefold()

        # /followme ကို Bot message ကို Reply ထောက်ထားခြင်း
        reply = message.reply_to_message if message else None
        reply_is_bot = bool(
            reply
            and reply.from_user
            and reply.from_user.id == bot.id
        )

        # /followme သို့မဟုတ် /followme @nickyfk_bot
        if not value or requested == bot_username or reply_is_bot:
            return chat

    if not value:
        return None

    # Numeric Group ID
    if re.fullmatch(r"-?\d+", value):
        return await context.bot.get_chat(int(value))

    # Public Group URL or username
    username = None

    if value.startswith("@"):
        username = value[1:]
    elif value.startswith(("https://t.me/", "http://t.me/")):
        parsed = urlparse(value)
        path = parsed.path.strip("/")

        if path.startswith("+") or path.startswith("joinchat/"):
            return None

        username = path.split("/")[0]

    if username:
        if not re.fullmatch(r"[A-Za-z0-9_]{5,}", username):
            return None
        return await context.bot.get_chat("@" + username)

    return None



async def followme_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return

    message = update.effective_message
    value = " ".join(context.args).strip() if context.args else None
    stage = "START"

    try:
        stage = "RESOLVE_GROUP"

        if value and re.fullmatch(r"-?\\d+", value):
            chat_id = int(value)

            if chat_id >= 0:
                raise ValueError("Group ID မှာ -100 ပါတဲ့ အနုတ် ID အပြည့်အစုံ ပေးပါ။")

            target = await context.bot.get_chat(chat_id)

            if not is_group(target):
                raise ValueError("ဒီ ID က Group / Supergroup မဟုတ်ပါ။")
        else:
            target = await resolve_group(update, context, value)

            if not target or not is_group(target):
                raise ValueError("Group ကို ရှာမတွေ့ပါ။")

        chat_id = target.id
        title = target.title or "Unknown Group"
        username = target.username or ""

        stage = "SAVE_BLOCK"
        save_block(chat_id, title, username)

        report = (
            "<blockquote>🚫 BLOCK GROUP\n\n"
            f"Group: {html.escape(title)}\n"
            f"ID: {chat_id}\n\n"
            "✅ Block စာရင်းထဲ သိမ်းပြီးပါပြီ။\n"
            "📤 Bot က Group မှ ထွက်ခွာပါမယ်။"
            "</blockquote>"
        )

        stage = "LEAVE_GROUP"
        await context.bot.leave_chat(chat_id)

        stage = "OWNER_REPORT"
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=report,
            parse_mode="HTML"
        )

        logger.info("FOLLOWME SUCCESS: %s", chat_id)

    except Exception as e:
        logger.exception("FOLLOWME failed at stage=%s", stage)

        error_text = (
            "❌ FOLLOWME မအောင်မြင်ပါ။\n\n"
            f"Stage: {stage}\n"
            f"Error: {type(e).__name__}: {str(e)[:1500]}"
        )

        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=error_text
            )
        except Exception:
            logger.exception("FOLLOWME ERROR REPORT FAILED")


async def unbg_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user

    if not is_owner(update):
        if message:
            await message.reply_text("<blockquote>❌ Owner only.</blockquote>", parse_mode="HTML")
        logger.warning("UNBG denied: user_id=%s", user.id if user else None)
        return

    value = " ".join(context.args).strip() if context.args else None

    try:
        if not value or not re.fullmatch(r"-?\d+", value):
            await message.reply_text("<blockquote>အသုံးပြုပုံ: /unbg 1004474763913</blockquote>", parse_mode="HTML")
            return

        chat_id = int(value)

        # 100... ID ကို -100... Group ID အဖြစ် ပြောင်းမည်။
        if chat_id > 0:
            if str(chat_id).startswith("100"):
                chat_id = -chat_id
            else:
                chat_id = int("-100" + str(chat_id))
        logger.info("UNBG requested: owner=%s chat_id=%s", user.id, chat_id)

        # Telegram group ID ကို -100 prefix မပါဘဲ ပေးထားလျှင်လည်း စစ်ဆေးမည်။
        candidates = {chat_id}
        if chat_id > 0:
            candidates.add(-chat_id)
            if not str(chat_id).startswith("100"):
                candidates.add(int("-100" + str(chat_id)))

        removed = False
        for candidate in candidates:
            if remove_block(candidate):
                removed = True
                logger.info("UNBG removed chat_id=%s", candidate)
                break

        if removed:
            await message.reply_text(
                "<blockquote>✅ UNBLOCK GROUP\n\n"
                f"Group ID: <code>{chat_id}</code>\n"
                "Block စာရင်းမှ ဖယ်ရှားပြီးပါပြီ။</blockquote>",
                parse_mode="HTML"
            )
        else:
            await message.reply_text(
                "<blockquote>ℹ️ ဒီ Group က Block စာရင်းထဲမှာ မရှိပါဘူး။\n"
                f"Group ID: <code>{chat_id}</code></blockquote>",
                parse_mode="HTML"
            )

    except Exception as e:
        logger.exception("UNBG failed")
        if message:
            await message.reply_text(f"<blockquote>❌ UNBG Error: {type(e).__name__}: {html.escape(str(e))}</blockquote>", parse_mode="HTML")


async def bgs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return

    rows = get_blocked_groups()

    if not rows:
        await update.effective_message.reply_text(
            "<blockquote>📋 BLOCK GROUPS\n\n"
            "လက်ရှိ Block လုပ်ထားတဲ့ Group မရှိသေးပါ။</blockquote>",
            parse_mode="HTML"
        )
        return

    lines = ["🚫 BLOCK GROUPS"]

    for index, row in enumerate(rows, 1):
        title = row["title"] or "Unknown Group"
        lines.append(
            f"{index}. {html.escape(title)}\n"
            f"🆔 <code>{row['chat_id']}</code>"
        )

    text = "<blockquote>" + "\n\n".join(lines) + "</blockquote>"

    # Telegram message length protection
    for start in range(0, len(text), 3500):
        await update.effective_message.reply_text(
            text[start:start + 3500],
            parse_mode="HTML"
        )


async def blocked_group_member_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    member_update = update.my_chat_member

    if not member_update:
        return

    chat = member_update.chat

    if not is_group(chat):
        return

    old_member = member_update.old_chat_member
    new_member = member_update.new_chat_member

    # Only act when the bot is actually in the group.
    status = new_member.status
    is_inside = (
        status in ("member", "administrator", "creator")
        or (
            status == "restricted"
            and getattr(new_member, "is_member", False)
        )
    )

    if not is_inside or not is_blocked(chat.id):
        return

    logger.warning(
        "BLOCKED GROUP DETECTED: %s (%s). Leaving...",
        chat.title, chat.id
    )

    try:
        await context.bot.leave_chat(chat.id)
        logger.info("AUTO LEFT BLOCKED GROUP: %s", chat.id)
    except Exception:
        logger.exception(
            "AUTO LEAVE FAILED: group=%s",
            chat.id
        )


async def blocked_group_guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat

    if not chat and update.my_chat_member:
        chat = update.my_chat_member.chat

    if not is_group(chat) or not is_blocked(chat.id):
        return

    message = update.effective_message
    user = update.effective_user
    command = ""

    if message and message.text and message.text.startswith("/"):
        command = message.text.split()[0].split("@")[0].lower()

    # Owner management commands remain usable.
    if user and int(user.id) == int(OWNER_ID):
        if command in ("/unbg", "/bgs", "/followme"):
            return

    # If the bot was added again, try to leave immediately.
    if update.my_chat_member:
        member = update.my_chat_member.new_chat_member
        status = member.status
        inside = (
            status in ("member", "administrator", "creator")
            or (status == "restricted" and getattr(member, "is_member", False))
        )
        if inside:
            try:
                await context.bot.leave_chat(chat.id)
                logger.warning("AUTO LEFT BLOCKED GROUP: %s", chat.id)
            except Exception:
                logger.exception("AUTO LEAVE FAILED: %s", chat.id)

    raise ApplicationHandlerStop


def register_group_follow_handlers(app):
    init_follow_db()

    app.add_handler(
        TypeHandler(Update, blocked_group_guard),
        group=-1000
    )

    app.add_handler(
        ChatMemberHandler(
            blocked_group_member_update,
            ChatMemberHandler.MY_CHAT_MEMBER
        ),
        group=-999
    )

    app.add_handler(
        CommandHandler("followme", followme_command),
        group=-5
    )

    app.add_handler(
        CommandHandler("unbg", unbg_command),
        group=-5
    )

    app.add_handler(
        CommandHandler("bgs", bgs_command),
        group=-5
    )

    app.add_handler(
        ChatMemberHandler(
            blocked_group_member_update,
            ChatMemberHandler.MY_CHAT_MEMBER
        ),
        group=0
    )

    logger.info("GROUP FOLLOW SYSTEM READY")
