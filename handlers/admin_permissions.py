import sqlite3
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler

from config import OWNER_ID

DB = Path(__file__).resolve().parents[1] / "data" / "memory.db"

ALL_FIELDS = [
    "can_change_info",
    "can_post_messages",
    "can_edit_messages",
    "can_delete_messages",
    "can_invite_users",
    "can_restrict_members",
    "can_pin_messages",
    "can_promote_members",
    "is_anonymous",
    "can_manage_chat",
    "can_manage_video_chats",
    "can_manage_topics",
    "can_post_stories",
    "can_edit_stories",
    "can_delete_stories",
    "can_manage_direct_messages",
    "can_manage_tags",
]

PERMISSIONS = [
    ("info", "Change Group Info", ("can_change_info",)),
    ("delete", "Delete Messages", ("can_delete_messages",)),
    ("ban", "Ban Users", ("can_restrict_members",)),
    ("invite", "Invite Users via Link", ("can_invite_users",)),
    ("pin", "Pin Messages", ("can_pin_messages",)),
    ("tags", "Edit Member Tags", ("can_manage_tags",)),
    ("stories", "Manage Stories", (
        "can_post_stories",
        "can_edit_stories",
        "can_delete_stories",
    )),
    ("welcome", "Manage Welcome Messages", ()),
    ("live", "Manage Live Streams", ("can_manage_video_chats",)),
    ("promote", "Add New Admins", ("can_promote_members",)),
    ("anonymous", "Remain Anonymous", ("is_anonymous",)),
]


def init_permission_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB, timeout=15) as con:
        con.execute("PRAGMA busy_timeout=15000")
        con.execute("""
            CREATE TABLE IF NOT EXISTS nicky_admin_permissions (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                permission TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id, user_id, permission)
            )
        """)


def get_welcome_permission(chat_id, user_id):
    init_permission_db()
    with sqlite3.connect(DB, timeout=15) as con:
        row = con.execute("""
            SELECT enabled
            FROM nicky_admin_permissions
            WHERE chat_id=? AND user_id=? AND permission='welcome'
        """, (chat_id, user_id)).fetchone()
    return bool(row and row[0])


def save_welcome_permission(chat_id, user_id, enabled):
    init_permission_db()
    with sqlite3.connect(DB, timeout=15) as con:
        con.execute("""
            INSERT INTO nicky_admin_permissions
            (chat_id, user_id, permission, enabled)
            VALUES (?, ?, 'welcome', ?)
            ON CONFLICT(chat_id, user_id, permission)
            DO UPDATE SET enabled=excluded.enabled
        """, (chat_id, user_id, int(enabled)))


def permission_state(chat_id, user_id, member, key, fields):
    if key == "welcome":
        return get_welcome_permission(chat_id, user_id)

    return all(bool(getattr(member, field, False)) for field in fields)


def make_panel(chat_id, user_id, member):
    rows = []
    buttons = []

    for key, label, fields in PERMISSIONS:
        if key == "welcome":
            enabled = get_welcome_permission(chat_id, user_id)
            status = "ON" if enabled else "OFF"
        elif key == "stories":
            count = sum(
                bool(getattr(member, field, False))
                for field in fields
            )
            enabled = count == 3
            status = f"{count}/3"
        else:
            enabled = bool(getattr(member, fields[0], False))
            status = "ON" if enabled else "OFF"

        icon = "🟢" if enabled else "🔴"

        buttons.append(
            InlineKeyboardButton(
                f"{icon} {label} {status}",
                callback_data=f"ap_t|{chat_id}|{user_id}|{key}", style="primary"
            )
        )

    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i + 2])

    rows.append([
        InlineKeyboardButton(
            "🔄 Refresh",
            callback_data=f"ap_r|{chat_id}|{user_id}", style="primary"
        )
    ])

    return InlineKeyboardMarkup(rows)


async def handle_permission_start(update, context):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not message or not user or not chat or chat.type != "private":
        return False

    if not context.args or not context.args[0].startswith("ap_"):
        return False

    try:
        parts = context.args[0].split("_")
        if len(parts) != 4:
            raise ValueError

        chat_id = int(parts[1])
        target_id = int(parts[2])
        actor_id = int(parts[3])
    except (ValueError, TypeError):
        await message.reply_text("❌ Permission Link မမှန်ပါ။")
        return True

    # Only the person who promoted this admin or the owner can open
    # this specific permission link.
    if user.id not in (OWNER_ID, actor_id, target_id):
        await message.reply_text("❌ ဒီ Permission Link ကို အသုံးပြုခွင့်မရှိပါ။")
        return True

    try:
        actor = await context.bot.get_chat_member(chat_id, user.id)
        target = await context.bot.get_chat_member(chat_id, target_id)
        bot_member = await context.bot.get_chat_member(
            chat_id, context.bot.id
        )
    except Exception:
        await message.reply_text("❌ Group Admin အချက်အလက် ရယူမရပါ။")
        return True

    if target.status != "administrator":
        await message.reply_text("ဒီ User က Admin မဟုတ်တော့ပါ။")
        return True

    # Target admin may open their own permission panel.
    if user.id not in (OWNER_ID, target_id):
        if (
            actor.status != "creator"
            and not getattr(actor, "can_promote_members", False)
        ):
            await message.reply_text("❌ သင့်မှာ Promote Members Permission မရှိပါ။")
            return True

    if (
        bot_member.status not in ("administrator", "creator")
        or not getattr(bot_member, "can_promote_members", False)
    ):
        await message.reply_text(
            "❌ Bot မှာ Promote Members Permission မရှိပါ။"
        )
        return True

    await message.reply_text(
        "⚙️ <b>NICKY BOT ADMIN PERMISSIONS</b>\n\n"
        f"👤 Admin ID: <code>{target_id}</code>\n"
        f"🆔 Group ID: <code>{chat_id}</code>\n\n"
        "အောက်ပါ Permission ၁၁ မျိုးကို ON / OFF ပြောင်းနိုင်ပါတယ်။",
        parse_mode="HTML",
        reply_markup=make_panel(chat_id, target_id, target)
    )
    return True


async def permission_callback(update, context):
    query = update.callback_query
    user = query.from_user

    try:
        parts = query.data.split("|")
        action = parts[0]
        chat_id = int(parts[1])
        target_id = int(parts[2])
    except Exception:
        await query.answer("Invalid data", show_alert=True)
        return

    if query.message.chat.type != "private":
        await query.answer("Private Chat မှာသာ အသုံးပြုပါ။", show_alert=True)
        return

    owner = user.id == OWNER_ID

    try:
        actor = await context.bot.get_chat_member(chat_id, user.id)
        target = await context.bot.get_chat_member(chat_id, target_id)
        bot_member = await context.bot.get_chat_member(
            chat_id, context.bot.id
        )
    except Exception:
        await query.answer("Group အချက်အလက် မရပါ။", show_alert=True)
        return

    if target.status != "administrator":
        await query.answer("ဒီ User က Admin မဟုတ်တော့ပါ။", show_alert=True)
        return

    # Allow owner, original promoter, or the target admin.
    if not owner and user.id != target_id and (
        actor.status != "creator"
        and not getattr(actor, "can_promote_members", False)
    ):
        await query.answer("❌ Permission မရှိပါ။", show_alert=True)
        return

    if (
        bot_member.status not in ("administrator", "creator")
        or not getattr(bot_member, "can_promote_members", False)
    ):
        await query.answer("Bot Promote Permission မရှိပါ။", show_alert=True)
        return

    if action == "ap_r":
        await query.answer()
        await query.edit_message_text(
            "⚙️ <b>NICKY BOT ADMIN PERMISSIONS</b>\n\n"
            f"👤 Admin ID: <code>{target_id}</code>\n"
            f"🆔 Group ID: <code>{chat_id}</code>",
            parse_mode="HTML",
            reply_markup=make_panel(chat_id, target_id, target)
        )
        return

    if action != "ap_t" or len(parts) != 4:
        await query.answer("Invalid action", show_alert=True)
        return

    key = parts[3]
    selected = next(
        (item for item in PERMISSIONS if item[0] == key),
        None
    )

    if not selected:
        await query.answer("Permission မတွေ့ပါ။", show_alert=True)
        return

    _, label, fields = selected

    # Non-owner can only change rights they personally possess.
    if not owner:
        if key == "welcome":
            allowed = (
                actor.status == "creator"
                or getattr(actor, "can_change_info", False)
            )
        else:
            allowed = (
                actor.status == "creator"
                or all(getattr(actor, field, False) for field in fields)
            )

        if not allowed:
            await query.answer(
                "❌ သင့်မှာ ဒီ Permission ကို ပြောင်းခွင့်မရှိပါ။",
                show_alert=True
            )
            return

    try:
        if key == "welcome":
            current = get_welcome_permission(chat_id, target_id)
            save_welcome_permission(chat_id, target_id, not current)

        else:
            current = permission_state(
                chat_id, target_id, target, key, fields
            )
            new_value = not current

            # Preserve every other current right.
            rights = {
                field: bool(getattr(target, field, False))
                for field in ALL_FIELDS
            }

            for field in fields:
                rights[field] = new_value

            # Hidden baseline: keep the admin status while the
            # eleven displayed permissions are switched OFF.
            rights["can_manage_chat"] = True

            await context.bot.promote_chat_member(
                chat_id=chat_id,
                user_id=target_id,
                **rights
            )

        target = await context.bot.get_chat_member(chat_id, target_id)

        await query.answer(
            f"{label}: {'OFF' if current else 'ON'}"
        )

        await query.edit_message_text(
            "⚙️ <b>NICKY BOT ADMIN PERMISSIONS</b>\n\n"
            f"👤 Admin ID: <code>{target_id}</code>\n"
            f"🆔 Group ID: <code>{chat_id}</code>\n\n"
            "Permission ၁၁ မျိုးကို ပြင်ဆင်နိုင်ပါတယ်။",
            parse_mode="HTML",
            reply_markup=make_panel(chat_id, target_id, target)
        )

    except Exception as exc:
        await query.answer(
            "❌ Permission ပြောင်းလို့မရပါ။ Bot Admin Rights ကိုစစ်ပါ။",
            show_alert=True
        )
        print("ADMIN PERMISSION ERROR:", repr(exc))


async def permission_demote_callback(update, context):
    query = update.callback_query
    user = query.from_user

    try:
        _, chat_id, target_id = query.data.split(":")
        chat_id = int(chat_id)
        target_id = int(target_id)
    except Exception:
        await query.answer("Invalid data", show_alert=True)
        return

    if user.id != OWNER_ID:
        try:
            actor = await context.bot.get_chat_member(chat_id, user.id)
            if (
                actor.status != "creator"
                and not getattr(actor, "can_promote_members", False)
            ):
                await query.answer("❌ Permission မရှိပါ။", show_alert=True)
                return
        except Exception:
            await query.answer("Admin အခြေအနေ စစ်ဆေးမရပါ။", show_alert=True)
            return

    try:
        bot_member = await context.bot.get_chat_member(
            chat_id, context.bot.id
        )
        target = await context.bot.get_chat_member(chat_id, target_id)

        if target.status != "administrator":
            await query.answer("ဒီ User က Admin မဟုတ်ပါ။", show_alert=True)
            return

        if (
            bot_member.status not in ("administrator", "creator")
            or not getattr(bot_member, "can_promote_members", False)
        ):
            await query.answer("Bot Promote Permission မရှိပါ။", show_alert=True)
            return

        rights = {field: False for field in ALL_FIELDS}

        await context.bot.promote_chat_member(
            chat_id=chat_id,
            user_id=target_id,
            **rights
        )

        init_permission_db()
        with sqlite3.connect(DB, timeout=15) as con:
            con.execute("""
                DELETE FROM nicky_admin_permissions
                WHERE chat_id=? AND user_id=?
            """, (chat_id, target_id))

        await query.answer("Admin ရာထူးဖြုတ်ပြီးပါပြီ။", show_alert=True)
        await query.edit_message_text(
            "<blockquote><b>⬇️ Admin ရာထူးဖြုတ်ပြီးပါပြီ။</b></blockquote>",
            parse_mode="HTML"
        )

    except Exception as exc:
        print("ADMIN DEMOTE ERROR:", repr(exc))
        await query.answer("❌ Admin ရာထူးဖြုတ်လို့မရပါ။", show_alert=True)


def register_admin_permission_handlers(app):
    init_permission_db()

    app.add_handler(
        CallbackQueryHandler(
            permission_callback,
            pattern=r"^ap_[tr]\|"
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            permission_demote_callback,
            pattern=r"^ap_demote:"
        )
    )
