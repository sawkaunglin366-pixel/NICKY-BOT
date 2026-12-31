import logging
import copy
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters
)

from config import OWNER_ID

logger = logging.getLogger(__name__)
from database import add_media_reply, get_reply_items, delete_reply_item, update_reply_buttons
from database import (
    add_memory,
    delete_keyword,
    delete_reply,
    edit_reply,
    list_keywords,
    search_memory,
    get_stats,
    backup_database,
    get_users,
    get_groups,
    get_logs,
    get_setting,
    set_setting,
    add_log,
)


def is_owner(update):
    user = update.effective_user
    return bool(user and user.id == OWNER_ID)


async def ownerhelp(update, context):
    if not is_owner(update):
        return

    await update.effective_message.reply_text(
        "👑 FUNK OWNER COMMANDS\n\n"
        "/pin - Pin replied message\n"
        "/unpin - Unpin message\n"
        "/promote - Promote member to admin\n"
        "/demote - Remove admin privileges\n"
"/dashboard - Dashboard\n"
        "/addreply keyword - Save replied message as a random reply\n"
        "/delete keyword - Delete keyword\n"
        "/delreply keyword | reply - Delete reply\n"
        "/search keyword - Search memory\n"
        "/list - Memory list\n"
        "/users - User list\n"
        "/groups - Group list\n"
        "/logs - Recent logs\n"
        "/stats - Statistics\n"
        "/settings - Settings\n"
        "/toggle name - ON/OFF setting\n"
        "/backup - Database backup\n"
        "\n🚫 GROUP FOLLOW / BLOCK\n"
        "/followme - Group ကို Block လုပ်ရန်\n"
        "/unbg - Block Group ကို ပြန်ဖွင့်ရန်\n"
        "/bgs - Block Groups စာရင်းကြည့်ရန်\n"
        "/ads - Copy ads to users and groups\n"
        "/adsfor - Forward ads to users and groups"
        "\n.raon - Group အားလုံး Auto Reply ဖွင့်ရန်"
        "\n.raoff - Group အားလုံး Auto Reply ပိတ်ရန်"
    )


async def delete_command(update, context):
    if not is_owner(update):
        return

    if not context.args:
        await update.effective_message.reply_text("အသုံးပြုပုံ: /delete keyword")
        return

    count = delete_keyword(" ".join(context.args))
    await update.effective_message.reply_text(f"🗑 ဖျက်ပြီးသော Reply: {count}")








def build_delreply_page(keyword, page=0):
    items = get_reply_items(keyword)
    per_page = 10

    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(int(page), pages - 1))

    selected = items[page * per_page:(page + 1) * per_page]

    lines = [
        f"🗑 DELETE REPLY: {keyword}",
        f"📦 Total: {total} | Page: {page + 1}/{pages}",
        "",
    ]

    keyboard = []

    for item in selected:
        item_id = int(item["id"])
        kind = item["kind"]

        if kind == "T":
            preview = " ".join(str(item.get("preview") or "").split())
            if len(preview) > 100:
                preview = preview[:100] + "..."
            lines.append(f"📝 TEXT #{item_id}\n{preview}\n")
        else:
            media_type = item.get("file_type") or "old saved media"
            caption = item.get("caption") or ""
            lines.append(
                f"📦 MEDIA #{item_id} ({media_type})\n"
                f"{caption[:80]}\n"
            )

        keyboard.append([
            InlineKeyboardButton(
                f"👁 Preview #{item_id}",
                callback_data=f"drp:p:{kind}:{item_id}:{page}", style="primary"
            ),
            InlineKeyboardButton(
                f"🗑 Delete #{item_id}",
                callback_data=f"drp:d:{kind}:{item_id}:{page}", style="danger"
            )
        ])

    nav = []

    if page > 0:
        nav.append(
            InlineKeyboardButton(
                "⬅️ Back",
                callback_data=f"drp:n:{page - 1}", style="primary"
            )
        )

    if page < pages - 1:
        nav.append(
            InlineKeyboardButton(
                "Next ➡️",
                callback_data=f"drp:n:{page + 1}", style="primary"
            )
        )

    if nav:
        keyboard.append(nav)

    if total == 0:
        lines = [
            f"🗑 DELETE REPLY: {keyword}",
            "✅ Reply မရှိပါ။"
        ]

    return (
        "\n".join(lines),
        InlineKeyboardMarkup(keyboard) if keyboard else None
    )


async def delreply_command(update, context):
    if not is_owner(update):
        return

    if not context.args:
        await update.effective_message.reply_text(
            "အသုံးပြုပုံ: /delreply keyword"
        )
        return

    keyword = " ".join(context.args).strip()

    if not keyword:
        return

    context.user_data["delreply_keyword"] = keyword

    text, markup = build_delreply_page(keyword, 0)

    await update.effective_message.reply_text(
        text,
        reply_markup=markup
    )


async def delreply_callback(update, context):
    query = update.callback_query

    if not query:
        return

    if not query.from_user or query.from_user.id != OWNER_ID:
        await query.answer("⛔ Owner Only", show_alert=True)
        return

    try:
        parts = (query.data or "").split(":")

        if len(parts) < 3 or parts[0] != "drp":
            await query.answer("Invalid action", show_alert=True)
            return

        action = parts[1]
        keyword = context.user_data.get("delreply_keyword")

        if not keyword:
            await query.answer(
                "စာရင်းသက်တမ်းကုန်ပါပြီ။ /delreply ပြန်လုပ်ပါ။",
                show_alert=True
            )
            return

        if action == "n":
            page = int(parts[2])

            await query.answer()

            text, markup = build_delreply_page(keyword, page)

            await query.edit_message_text(
                text,
                reply_markup=markup
            )
            return

        if len(parts) != 5:
            await query.answer("Invalid callback data", show_alert=True)
            return

        kind = parts[2]
        item_id = int(parts[3])
        page = int(parts[4])

        if kind not in ("T", "M"):
            await query.answer("Invalid reply type", show_alert=True)
            return

        item = next(
            (
                x for x in get_reply_items(keyword)
                if x["kind"] == kind and int(x["id"]) == item_id
            ),
            None
        )

        if not item:
            await query.answer(
                "❌ Reply မတွေ့ပါ။",
                show_alert=True
            )
            return

        if action == "p":
            await query.answer("👁 Preview ပို့နေပါပြီ။")

            if kind == "T":
                preview = item.get("preview") or ""

                if not preview:
                    await query.message.reply_text(
                        "⚠️ ဒီ Text Reply မှာ စာသားမရှိပါ။"
                    )
                    return

                await query.message.reply_text(preview)
                return

            file_id = item.get("file_id")
            file_type = item.get("file_type")

            if file_id and file_type:
                sender = {
                    "photo": context.bot.send_photo,
                    "video": context.bot.send_video,
                    "animation": context.bot.send_animation,
                    "document": context.bot.send_document,
                    "sticker": context.bot.send_sticker,
                    "audio": context.bot.send_audio,
                    "voice": context.bot.send_voice,
                    "video_note": context.bot.send_video_note,
                }.get(file_type)

                if sender is None:
                    await query.message.reply_text(
                        f"⚠️ မသိသော Media အမျိုးအစား: {file_type}"
                    )
                    return

                kwargs = {
                    "chat_id": query.message.chat_id,
                    file_type: file_id,
                }

                if item.get("caption") and file_type not in (
                    "sticker", "voice", "video_note"
                ):
                    kwargs["caption"] = item["caption"]

                await sender(**kwargs)
                return

            source_chat_id = item.get("source_chat_id")
            source_message_id = item.get("source_message_id")

            if source_chat_id and source_message_id:
                try:
                    await context.bot.copy_message(
                        chat_id=query.message.chat_id,
                        from_chat_id=source_chat_id,
                        message_id=source_message_id
                    )
                except Exception:
                    logger.exception(
                        "Old media preview failed: id=%s",
                        item_id
                    )
                    await query.message.reply_text(
                        "⚠️ Media အဟောင်းကို ပြန်ယူလို့မရပါ။ "
                        "မူလ Message ကို ဖျက်ထားခြင်း သို့မဟုတ် "
                        "Bot က ဝင်ကြည့်ခွင့်မရှိခြင်း ဖြစ်နိုင်ပါတယ်။"
                    )
                return

            await query.message.reply_text(
                "⚠️ ဒီ Media မှာ file_id နဲ့ မူလ Message အချက်အလက် "
                "နှစ်မျိုးလုံး မရှိပါ။ ပြန်ယူလို့မရနိုင်ပါ။"
            )
            return

        if action == "d":
            deleted = delete_reply_item(kind, item_id)

            if not deleted:
                await query.answer(
                    "❌ Reply မတွေ့ပါ သို့မဟုတ် ဖျက်ပြီးသားပါ။",
                    show_alert=True
                )
                return

            await query.answer("✅ Reply ဖျက်ပြီးပါပြီ။")

            text, markup = build_delreply_page(keyword, page)

            await query.edit_message_text(
                text,
                reply_markup=markup
            )
            return

        await query.answer("Invalid action", show_alert=True)

    except Exception:
        logger.exception("delreply callback failed")

        try:
            await query.answer(
                "လုပ်ဆောင်မှု မအောင်မြင်ပါ။ Terminal error ကို စစ်ပါ။",
                show_alert=True
            )
        except Exception:
            pass


async def search_command(update, context):
    if not is_owner(update):
        return

    if not context.args:
        await update.effective_message.reply_text("အသုံးပြုပုံ: /search keyword")
        return

    rows = search_memory(" ".join(context.args))
    if not rows:
        await update.effective_message.reply_text("Memory မတွေ့ပါ။")
        return

    text = "\n".join(
        f"{row['id']}. {row['keyword']} → {row['reply']}"
        for row in rows
    )
    await update.effective_message.reply_text(text[:4000])


async def list_command(update, context):
    if not is_owner(update):
        return

    rows = list_keywords()
    if not rows:
        await update.effective_message.reply_text("Memory မရှိသေးပါ။")
        return

    text = "\n".join(
        f"• {row['keyword']} ({row['reply_count']} replies)"
        for row in rows
    )

    for i in range(0, len(text), 4000):
        await update.effective_message.reply_text(text[i:i + 4000])


async def dashboard_command(update, context):
    if not is_owner(update):
        return

    stats = get_stats()

    await update.effective_message.reply_text(
        "👑 FUNK FRIEND BOT DASHBOARD\n\n"
        f"👤 Users: {stats['users']}\n"
        f"👥 Groups: {stats['groups']}\n"
        f"🧠 Keywords: {stats['keywords']}\n"
        f"💬 Replies: {stats['replies']}\n"
        f"✉️ User Messages: {stats['messages']}"
    )


async def users_command(update, context):
    if not is_owner(update):
        return

    users = get_users(30)
    if not users:
        await update.effective_message.reply_text("User မရှိသေးပါ။")
        return

    lines = ["👤 RECENT USERS\n"]
    for user in users:
        username = f"@{user['username']}" if user["username"] else "No username"
        lines.append(
            f"• {user['first_name'] or 'Unknown'} | {username}\n"
            f"ID: {user['user_id']} | Messages: {user['message_count']}"
        )

    await update.effective_message.reply_text("\n".join(lines)[:4000])


async def groups_command(update, context):
    if not is_owner(update):
        return

    groups = get_groups()
    if not groups:
        await update.effective_message.reply_text("Group မရှိသေးပါ။")
        return

    lines = ["👥 GROUP LIST\n"]
    for group in groups:
        lines.append(
            f"• {group['title']}\n"
            f"ID: {group['chat_id']} | Messages: {group['message_count']}"
        )

    await update.effective_message.reply_text("\n".join(lines)[:4000])


async def logs_command(update, context):
    if not is_owner(update):
        return

    logs = get_logs(20)
    if not logs:
        await update.effective_message.reply_text("Log မရှိသေးပါ။")
        return

    lines = ["📋 RECENT LOGS\n"]
    for log in logs:
        lines.append(
            f"#{log['id']} | {log['action']}\n"
            f"User: {log['user_id']} | Chat: {log['chat_id']}\n"
            f"{log['details'] or '-'}"
        )

    await update.effective_message.reply_text("\n".join(lines)[:4000])



SETTING_NAMES = {
    "anti_ads": "📢 Bot Advertisement Delete",
}


def settings_keyboard():
    rows = []

    for name, label in SETTING_NAMES.items():
        enabled = get_setting(name, "0") == "1"
        status = "🟢 ON" if enabled else "🔴 OFF"

        rows.append([
            InlineKeyboardButton(
                f"{label}: {status}",
                callback_data=f"setting:{name}", style="success" if enabled else "danger"
            )
        ])

    return InlineKeyboardMarkup(rows)


async def settings_command(update, context):
    if not is_owner(update):
        return

    await update.effective_message.reply_text(
        "⚙️ FUNK FRIEND BOT SETTINGS\n\n"
        "အောက်က Button တွေကို နှိပ်ပြီး ON / OFF ပြောင်းနိုင်ပါတယ်။",
        reply_markup=settings_keyboard()
    )


async def settings_callback(update, context):
    query = update.callback_query

    if not query:
        return

    if not query.from_user or query.from_user.id != OWNER_ID:
        await query.answer("⛔ Owner Only", show_alert=True)
        return

    name = query.data.split(":", 1)[1]

    if name not in SETTING_NAMES:
        await query.answer("Unknown setting")
        return

    old = get_setting(name, "0")
    new = "0" if old == "1" else "1"

    set_setting(name, new)

    add_log(
        query.from_user.id,
        query.message.chat.id,
        "SETTING",
        f"{name}={new}"
    )

    await query.answer(
        f"{SETTING_NAMES[name]} {'ON' if new == '1' else 'OFF'}"
    )

    await query.edit_message_reply_markup(
        reply_markup=settings_keyboard()
    )


async def stats_command(update, context):
    if not is_owner(update):
        return

    stats = get_stats()
    await update.effective_message.reply_text(
        "📊 FUNK STATISTICS\n\n"
        + "\n".join(f"{key}: {value}" for key, value in stats.items())
    )


async def backup_command(update, context):
    if not is_owner(update):
        return

    path = backup_database()
    with open(path, "rb") as file:
        await update.effective_message.reply_document(
            document=file,
            filename="FUNK_MEMORY_BACKUP.db",
            caption="✅ Database Backup"
        )







async def setgroupwelcome_command(update, context):
    if not is_owner(update):
        return
    msg = update.effective_message
    source = msg.reply_to_message if msg else None
    if not source:
        await msg.reply_text("⚠️ Welcome စာကို Reply လုပ်ပြီး /setgroupwelcome ပို့ပါ။")
        return

    template = source.text_html or source.caption_html
    if not template:
        await msg.reply_text("⚠️ Text သို့မဟုတ် Caption ပါတဲ့ Message ကိုသာ သတ်မှတ်နိုင်ပါတယ်။")
        return

    set_setting("group_welcome_chat_id", source.chat_id)
    set_setting("group_welcome_message_id", source.message_id)
    set_setting("group_welcome_template", template)

    await msg.reply_text("✅ Group Welcome Custom Message သိမ်းပြီးပါပြီ။")


async def setgroupgoodbye_command(update, context):
    if not is_owner(update):
        return
    msg = update.effective_message
    source = msg.reply_to_message if msg else None
    if not source:
        await msg.reply_text("⚠️ Goodbye စာကို Reply လုပ်ပြီး /setgroupgoodbye ပို့ပါ။")
        return

    template = source.text_html or source.caption_html
    if not template:
        await msg.reply_text("⚠️ Text သို့မဟုတ် Caption ပါတဲ့ Message ကိုသာ သတ်မှတ်နိုင်ပါတယ်။")
        return

    set_setting("group_goodbye_chat_id", source.chat_id)
    set_setting("group_goodbye_message_id", source.message_id)
    set_setting("group_goodbye_template", template)

    await msg.reply_text("✅ Group Goodbye Custom Message သိမ်းပြီးပါပြီ။")

async def send_command(update, context):
    if not is_owner(update):
        return

    message = update.effective_message
    chat = update.effective_chat

    if not message:
        return

    if chat.type in ("group", "supergroup"):
        raw = message.text if message.text is not None else (message.caption or "")
        parts = raw.split(maxsplit=1)
        text = parts[1] if len(parts) > 1 else ""

        if text:
            prefix_units = len(raw[:len(raw) - len(text)].encode("utf-16-le")) // 2
            source_entities = (
                message.entities if message.text is not None
                else message.caption_entities
            ) or []

            entities = []
            for entity in source_entities:
                entity_start = entity.offset
                entity_end = entity.offset + entity.length

                if entity_end <= prefix_units:
                    continue

                clipped_start = max(entity_start, prefix_units)
                adjusted = copy.copy(entity)
                adjusted.offset = clipped_start - prefix_units
                adjusted.length = entity_end - clipped_start
                entities.append(adjusted)

            try:
                has_media = bool(
                    message.photo or message.video or message.animation
                    or message.document or message.audio or message.voice
                )

                if has_media:
                    await context.bot.copy_message(
                        chat_id=chat.id,
                        from_chat_id=message.chat_id,
                        message_id=message.message_id,
                        caption=text,
                        caption_entities=entities,
                        reply_markup=message.reply_markup,
                    )
                else:
                    await context.bot.send_message(
                        chat_id=chat.id,
                        text=text,
                        entities=entities,
                        reply_markup=message.reply_markup,
                    )

                await message.delete()
            except Exception:
                logger.exception("GROUP SE TEXT/MEDIA FAILED")
                await message.reply_text("❌ စာသား သို့မဟုတ် Media ပို့မရပါ။")
            return

        original = message.reply_to_message
        if not original:
            await message.reply_text(
                "⚠️ စာသားပို့ရန် .se စာသား ရိုက်ပါ။ "
                "မူရင်း Message ပို့ရန် Reply ထောက်ပြီး .se ရိုက်ပါ။"
            )
            return

        try:
            await context.bot.copy_message(
                chat_id=chat.id,
                from_chat_id=original.chat_id,
                message_id=original.message_id,
                reply_markup=original.reply_markup
            )
            await message.delete()
        except Exception:
            logger.exception("GROUP SE COPY FAILED")
            await message.reply_text("❌ Message ပို့မရပါ။")
        return

    if chat.type == "private":
        if message.reply_to_message:
            original = message.reply_to_message
            try:
                await context.bot.copy_message(
                    chat_id=-1005674021856,
                    from_chat_id=original.chat_id,
                    message_id=original.message_id,
                    reply_markup=original.reply_markup
                )
                await message.reply_text("✅ Group ထဲ ပို့ပြီးပါပြီ။")
            except Exception:
                logger.exception("OWNER GROUP COPY FAILED")
                await message.reply_text("❌ Copy ပို့မရပါ။")
            return

        prompt = await message.reply_text(
            "📩 ပို့လိုသော မူရင်း Message ကို ဒီစာကို Reply ပြန်ပို့ပါ။"
        )
        context.user_data["waiting_send_message"] = prompt.message_id

async def joinsend_command(update, context):
    if not is_owner(update):
        return

    if update.effective_chat.type != "private":
        await update.message.reply_text(
            "ဒီ Command ကို Private Chat မှာ အသုံးပြုပါ။"
        )
        return

    prompt = await update.message.reply_text(
        "📝 Join စာမျက်နှာမှာ ပြသမယ့် စာသားကို ဒီစာကို Reply ပြန်ပြီး ပို့ပေးပါ။"
    )

    context.user_data["waiting_join_text"] = prompt.message_id


async def joinsend_reply_handler(update, context):
    if not is_owner(update):
        return

    message = update.effective_message
    if not message:
        return

    send_prompt = context.user_data.get("waiting_send_message")

    if send_prompt:
        if (
            not message.reply_to_message
            or message.reply_to_message.message_id != send_prompt
        ):
            return

        try:
            await context.bot.copy_message(
                chat_id=-1005674021856,
                from_chat_id=message.chat_id,
                message_id=message.message_id,
                reply_markup=message.reply_markup
            )
            context.user_data.pop("waiting_send_message", None)
            await message.reply_text("✅ မူရင်း Message ကို Group ထဲ ပို့ပြီးပါပြီ။")
        except Exception:
            logger.exception("OWNER GROUP COPY FAILED")
            await message.reply_text("❌ Copy ပို့မရပါ။ Group Permission စစ်ပါ။")
        return

    prompt_id = context.user_data.get("waiting_join_text")
    if not prompt_id:
        return

    if (
        not message.reply_to_message
        or message.reply_to_message.message_id != prompt_id
    ):
        await message.reply_text(
            "⚠️ Bot ရဲ့ စာကို Reply ပြန်ပြီးမှ ပို့ပေးပါ။"
        )
        return

    set_setting("join_start_chat_id", message.chat_id)
    set_setting("join_start_message_id", message.message_id)
    context.user_data.pop("waiting_join_text", None)

    await message.reply_text(
        "✅ Owner ရဲ့ မူရင်း Join Message ကို သိမ်းဆည်းပြီးပါပြီ။"
    )


def register_owner_handlers(app):
    app.add_handler(MessageHandler((filters.ChatType.GROUPS | filters.ChatType.PRIVATE) & (filters.Regex(r"^\.se(?:@\w+)?(?:\s|$)") | filters.CaptionRegex(r"^\.se(?:@\w+)?(?:\s|$)")), send_command), group=10)
    app.add_handler(CommandHandler("joinsend", joinsend_command))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, joinsend_reply_handler), group=1)

    commands = [
        ("ownerhelp", ownerhelp),
        ("delete", delete_command),
        ("delreply", delreply_command),
        ("search", search_command),
        ("list", list_command),
        ("dashboard", dashboard_command),
        ("users", users_command),
        ("groups", groups_command),
        ("logs", logs_command),
        ("settings", settings_command),
        ("stats", stats_command),
        ("backup", backup_command),
            ("setwelcome", setwelcome_command),
        ("setgroupwelcome", setgroupwelcome_command),
        ("setgroupgoodbye", setgroupgoodbye_command),
    ]

    for name, handler in commands:
        app.add_handler(CommandHandler(name, handler))

    app.add_handler(CallbackQueryHandler(settings_callback, pattern=r"^setting:"))
    app.add_handler(CallbackQueryHandler(delreply_callback, pattern=r"^drp:"))
    app.add_handler(CallbackQueryHandler(reply_button_builder_callback, pattern=r"^arb:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, reply_button_input_handler), group=-3)

    app.add_handler(CommandHandler("addreply", addreply_command))
    app.add_handler(CommandHandler("addreplysame", addreplysame_command))
    app.add_handler(
        MessageHandler(
            filters.TEXT & filters.Regex(r"\.(?:raon|raoff)$"),
            owner_reply_all_toggle,
        ),
        group=-4,
    )
    app.add_handler(CommandHandler("dt", dt_command))
    app.add_handler(CallbackQueryHandler(dt_callback, pattern=r"^dt:"))





def extract_media(source):
    if source.photo:
        return source.photo[-1].file_id, "photo"
    if source.video:
        return source.video.file_id, "video"
    if source.animation:
        return source.animation.file_id, "animation"
    if source.document:
        return source.document.file_id, "document"
    if source.sticker:
        return source.sticker.file_id, "sticker"
    if source.audio:
        return source.audio.file_id, "audio"
    if source.voice:
        return source.voice.file_id, "voice"
    if source.video_note:
        return source.video_note.file_id, "video_note"
    return None, None



def reply_builder_menu(buttons):
    keyboard = [
        [InlineKeyboardButton("➕ Add Button", callback_data="arb:add")],
    ]
    if buttons:
        keyboard.append([
            InlineKeyboardButton("📋 Preview Buttons", callback_data="arb:preview")
        ])
    keyboard.extend([
        [InlineKeyboardButton("✅ Finish & Save", callback_data="arb:finish")],
        [InlineKeyboardButton("❌ Cancel", callback_data="arb:cancel")],
    ])
    return InlineKeyboardMarkup(keyboard)


async def start_reply_button_builder(msg, context, kind, item_id, keyword):
    context.user_data["arb_pending"] = {
        "kind": kind,
        "id": int(item_id),
        "keyword": keyword,
        "buttons": [],
        "phase": None,
    }
    await msg.reply_text(
        f"🎛 Inline Button Builder\n🔑 Keyword: {keyword}\n🔘 Buttons: 0",
        reply_markup=reply_builder_menu([])
    )


async def reply_button_builder_callback(update, context):
    query = update.callback_query
    if not query:
        return
    if query.from_user.id != OWNER_ID:
        await query.answer("Owner သာ အသုံးပြုနိုင်ပါသည်။", show_alert=True)
        return

    pending = context.user_data.get("arb_pending")
    data = query.data or ""
    if not pending:
        await query.answer("Builder Session မရှိတော့ပါ။", show_alert=True)
        return

    if data == "arb:add":
        types = [
            ("🌐 URL", "url"),
            ("💬 Callback", "callback"),
            ("📱 Web App", "web_app"),
            ("🔎 Switch Inline", "switch_inline_query"),
            ("💬 Switch Current Chat", "switch_inline_query_current_chat"),
            ("👥 Switch Chosen Chat", "switch_inline_query_chosen_chat"),
            ("📋 Copy Text", "copy_text"),
        ]
        keyboard = [
            [InlineKeyboardButton(label, callback_data=f"arb:type:{kind}")]
            for label, kind in types
        ]
        keyboard.append([InlineKeyboardButton("↩️ Back", callback_data="arb:back")])
        await query.edit_message_text(
            "Button အမျိုးအစား ရွေးချယ်ပါ။",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        await query.answer()
        return

    if data == "arb:back":
        await query.edit_message_text(
            f"🎛 Button Builder\n🔑 {pending['keyword']}\n"
            f"🔘 Buttons: {len(pending['buttons'])}",
            reply_markup=reply_builder_menu(pending["buttons"])
        )
        await query.answer()
        return

    if data.startswith("arb:type:"):
        kind = data.split(":", 2)[2]
        pending["new_button"] = {"type": kind}
        pending["phase"] = "label"
        await query.edit_message_text("Button မှာ ပေါ်မယ့် စာသားကို ပို့ပါ။ (အများဆုံး 64 characters)")
        await query.answer()
        return

    if data.startswith("arb:style:"):
        style = data.split(":", 2)[2]
        button = pending.get("new_button")
        if not button:
            await query.answer("Button Data မရှိပါ။", show_alert=True)
            return
        button["style"] = style
        pending["buttons"].append(button)
        pending.pop("new_button", None)
        pending["phase"] = None
        await query.edit_message_text(
            f"🎛 Button Builder\n🔑 {pending['keyword']}\n"
            f"🔘 Buttons: {len(pending['buttons'])}",
            reply_markup=reply_builder_menu(pending["buttons"])
        )
        await query.answer("Button ထည့်ပြီးပါပြီ။")
        return

    if data == "arb:preview":
        lines = [
            f"{i}. {b['text']} — {b['type']} [{b.get('style', 'primary')}]"
            for i, b in enumerate(pending["buttons"], 1)
        ]
        await query.answer("\n".join(lines)[:1900] or "Button မရှိသေးပါ။", show_alert=True)
        return

    if data == "arb:finish":
        saved = update_reply_buttons(pending["kind"], pending["id"], pending["buttons"])
        if not saved:
            await query.answer("Database Update မအောင်မြင်ပါ။", show_alert=True)
            return
        context.user_data.pop("arb_pending", None)
        await query.edit_message_text(
            f"✅ Buttons သိမ်းပြီးပါပြီ။\n🔑 {pending['keyword']}\n"
            f"🔘 Buttons: {len(pending['buttons'])}"
        )
        await query.answer()
        return

    if data == "arb:cancel":
        context.user_data.pop("arb_pending", None)
        await query.edit_message_text("Button Builder ပယ်ဖျက်ပြီးပါပြီ။ Reply ကို Button မပါဘဲ သိမ်းထားပါတယ်။")
        await query.answer()
        return

    await query.answer()


async def reply_button_input_handler(update, context):
    if not is_owner(update):
        return
    pending = context.user_data.get("arb_pending")
    if not pending or not pending.get("phase"):
        return
    message = update.effective_message
    if not message or not message.text:
        return

    value = message.text.strip()
    phase = pending["phase"]

    if phase == "label":
        if not value or len(value) > 64:
            await message.reply_text("Button စာသားကို 1 မှ 64 characters အတွင်း ပို့ပါ။")
            return
        pending["new_button"]["text"] = value
        pending["phase"] = "value"
        prompts = {
            "url": "ဖွင့်မယ့် URL ကို ပို့ပါ။",
            "callback": "Button နှိပ်တဲ့အခါ ပြမယ့် Alert စာသားကို ပို့ပါ။",
            "web_app": "Web App HTTPS URL ကို ပို့ပါ။",
            "switch_inline_query": "Inline Query စာသားကို ပို့ပါ။",
            "switch_inline_query_current_chat": "လက်ရှိ Chat ထဲထည့်မယ့် Query ကို ပို့ပါ။",
            "switch_inline_query_chosen_chat": "Chosen Chat အတွက် Query ကို ပို့ပါ။",
            "copy_text": "Copy လုပ်စေချင်တဲ့ စာသားကို ပို့ပါ။",
        }
        await message.reply_text(prompts[pending["new_button"]["type"]])
        return

    if phase == "value":
        kind = pending["new_button"]["type"]
        if kind in ("url", "web_app"):
            from urllib.parse import urlparse
            parsed = urlparse(value)
            allowed = ("https",) if kind == "web_app" else ("https", "http")
            if parsed.scheme not in allowed or not parsed.netloc:
                await message.reply_text("မှန်ကန်တဲ့ URL ကို ပြန်ပို့ပါ။")
                return
        if kind == "copy_text" and len(value) > 256:
            await message.reply_text("Copy Text အများဆုံး 256 characters ဖြစ်ရပါမယ်။")
            return

        pending["new_button"]["value"] = value
        pending["phase"] = "style"
        keyboard = [[
            InlineKeyboardButton("🔵 Blue", callback_data="arb:style:primary"),
            InlineKeyboardButton("🟢 Green", callback_data="arb:style:success"),
            InlineKeyboardButton("🔴 Red", callback_data="arb:style:danger"),
        ]]
        await message.reply_text("Button အရောင် ရွေးချယ်ပါ။", reply_markup=InlineKeyboardMarkup(keyboard))



async def addreply_command(update, context):
    if not is_owner(update):
        return

    from pathlib import Path
    import uuid

    msg = update.effective_message
    source = msg.reply_to_message

    if not context.args:
        await msg.reply_text(
            "အသုံးပြုပုံ: မူရင်း Message ကို Reply လုပ်ပြီး /addreply keyword"
        )
        return

    if not source:
        await msg.reply_text(
            "⚠️ သိမ်းမဲ့ Message ကို Reply လုပ်ပြီး /addreply keyword ပို့ပါ။"
        )
        return

    keyword = " ".join(context.args).strip()

    # Text and emoji
    if source.text is not None:
        saved = add_memory(
            keyword,
            source.text,
            entities=[e.to_dict() for e in (source.entities or [])],
            return_id=True,
        )
        if saved:
            await start_reply_button_builder(msg, context, "text", saved, keyword)
        else:
            await msg.reply_text("⚠️ Text သိမ်းမရပါ။")
        return

    # Protected content ကို ကျော်လွှားပြီး သိမ်းခြင်း မလုပ်ပါ။
    if getattr(source, "has_protected_content", False):
        await msg.reply_text(
            "⚠️ ဒီ Message က Protected Content ဖြစ်လို့ သိမ်းမရပါ။"
        )
        return

    file_id, file_type = extract_media(source)

    if not file_id or not file_type:
        await msg.reply_text("⚠️ ဒီ Message အမျိုးအစားကို မသိမ်းနိုင်ပါ။")
        return

    # App files: Telegram file_id only
    app_extensions = {".apk", ".xapk", ".apks", ".aab"}
    app_name = source.document.file_name if source.document else ""
    app_suffix = Path(app_name).suffix.lower()

    if file_type == "document" and app_suffix in app_extensions:
        saved = add_media_reply(
            keyword,
            file_type="document",
            caption=source.caption,
            caption_entities=[
                e.to_dict() for e in (source.caption_entities or [])
            ],
            source_chat_id=source.chat_id,
            source_message_id=source.message_id,
            file_id=file_id,
            return_id=True,
        )
        if saved:
            await start_reply_button_builder(msg, context, "media", saved, keyword)
        else:
            await msg.reply_text("⚠️ Database ထဲ သိမ်းမရပါ။")
        return

    storage_dir = (
        Path(__file__).resolve().parent.parent
        / "storage" / "media"
    )
    storage_dir.mkdir(parents=True, exist_ok=True)

    target = None

    try:
        telegram_file = await context.bot.get_file(file_id)

        original_name = None

        if source.document:
            original_name = source.document.file_name
        elif source.audio:
            original_name = source.audio.file_name

        remote_path = getattr(telegram_file, "file_path", None) or ""
        suffix = Path(original_name or remote_path).suffix.lower()

        if not suffix or len(suffix) > 12 or not suffix[1:].isalnum():
            suffix = {
                "photo": ".jpg",
                "video": ".mp4",
                "animation": ".mp4",
                "sticker": ".webp",
                "voice": ".ogg",
                "audio": ".mp3",
                "video_note": ".mp4",
            }.get(file_type, ".bin")

        target = storage_dir / f"{uuid.uuid4().hex}{suffix}"

        await telegram_file.download_to_drive(
            custom_path=str(target)
        )

        saved = add_media_reply(
            keyword,
            file_type=file_type,
            caption=source.caption,
            caption_entities=[
                e.to_dict() for e in (source.caption_entities or [])
            ],
            local_path=str(target),
            source_chat_id=source.chat_id,
            source_message_id=source.message_id,
            file_id=file_id,
                return_id=True,
        )

        if not saved:
            target.unlink(missing_ok=True)
            await msg.reply_text("⚠️ Database ထဲ သိမ်းမရပါ။")
            return

        await msg.reply_text(
            f"✅ Media Local Storage ထဲ သိမ်းပြီးပါပြီ။\n"
            f"🔑 {keyword}\n"
            f"📦 {file_type}\n"
            f"💾 Local File"
        )

        await start_reply_button_builder(msg, context, "media", saved, keyword)

    except Exception:
        if target:
            target.unlink(missing_ok=True)

        logger.exception("Local media save failed")

        await msg.reply_text(
            "⚠️ Local Download မအောင်မြင်ပါ။ "
            "Media ကို Bot က Download လုပ်ခွင့်ရှိမရှိ စစ်ဆေးပါ။"
        )

async def addreplysame_command(update, context):
    if not is_owner(update):
        return

    msg = update.effective_message

    if len(context.args) < 2:
        await msg.reply_text(
            "အသုံးပြုပုံ: /addreplysame မူရင်း_keyword keyword_အသစ်\\n"
            "ဥပမာ: /addreplysame ok အိုခေ"
        )
        return

    from database import copy_keyword_replies

    source_keyword = context.args[0].strip()
    target_keyword = " ".join(context.args[1:]).strip()

    if not source_keyword or not target_keyword:
        await msg.reply_text("⚠️ Keyword မှန်ကန်စွာ ထည့်ပေးပါ။")
        return

    if source_keyword.casefold() == target_keyword.casefold():
        await msg.reply_text("⚠️ မူရင်းနဲ့ အသစ် Keyword တူနေပါတယ်။")
        return

    try:
        text_count, media_count = copy_keyword_replies(
            source_keyword,
            target_keyword
        )

        total = text_count + media_count
        if total == 0:
            await msg.reply_text(
                f"⚠️ '{source_keyword}' မှာ ကူးယူစရာ Reply မရှိပါ။"
            )
            return

        await msg.reply_text(
            "✅ Reply အားလုံး ကူးယူပြီးပါပြီ။\n"
            f"🔑 မူရင်း: {source_keyword}\n"
            f"🔑 အသစ်: {target_keyword}\n"
            f"📝 Text: {text_count} ခု\n"
            f"📦 Media: {media_count} ခု\n"
            f"📚 စုစုပေါင်း: {total} ခု"
        )
    except Exception:
        logger.exception("addreplysame failed")
        await msg.reply_text("⚠️ Reply ကူးယူရာမှာ အမှားဖြစ်နေပါတယ်။ Log ကို စစ်ဆေးပါ။")


async def is_owner_or_group_admin(update, context):
    user = update.effective_user
    chat = update.effective_chat

    if not user or not chat:
        return False

    if user.id == OWNER_ID:
        return True

    if chat.type not in ("group", "supergroup"):
        return False

    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        return member.status in ("administrator", "creator")
    except Exception:
        return False


async def owner_reply_all_toggle(update, context):
    message = update.effective_message
    if not message or not is_owner(update):
        return

    command = (message.text or "").strip().lower()
    if command == ".raon":
        set_setting("group_reply", "1")
        await message.reply_text("✅ Group အားလုံး Auto Reply ဖွင့်ပြီးပါပြီ။")
    elif command == ".raoff":
        set_setting("group_reply", "0")
        await message.reply_text("⛔ Group အားလုံး Auto Reply ပိတ်ပြီးပါပြီ။")


async def dt_command(update, context):
    if not await is_owner_or_group_admin(update, context):
        return

    message = update.effective_message
    source = message.reply_to_message

    if not source or not source.text:
        await message.reply_text(
            "⚠️ ဖျက်လိုသော Keyword မူရင်းစာကို Reply လုပ်ပြီး /dt ပို့ပါ။"
        )
        return

    keyword = source.text.strip()
    items = get_reply_items(keyword)

    if not items:
        await message.reply_text(
            f"⚠️ ဒီ Keyword မှာ Reply မရှိပါ။\n🔑 {keyword}"
        )
        return

    prompt = await message.reply_text(
        f"🗑 DELETE REPLY MENU\n\n"
        f"🔑 Keyword: {keyword}\n"
        f"📦 Total Replies: {len(items)}\n\n"
        f"ဖျက်မည့်ပုံစံကို ရွေးပါ။",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "🗑 1. Delete All",
                    callback_data="dt:all:0", style="danger"
                )
            ],
            [
                InlineKeyboardButton(
                    "📋 2. Delete One",
                    callback_data="dt:one:0:0", style="primary"
                )
            ]
        ])
    )

    context.chat_data.setdefault("dt_sessions", {})[
        str(prompt.message_id)
    ] = keyword


async def dt_render_list(query, context, prompt_id, page=0):
    keyword = context.chat_data.get("dt_sessions", {}).get(
        str(prompt_id)
    )

    if not keyword:
        await query.edit_message_text("⚠️ ဒီ Delete Session သက်တမ်းကုန်ပါပြီ။")
        return

    items = get_reply_items(keyword)
    per_page = 8
    total = len(items)

    if not total:
        await query.edit_message_text(
            f"✅ Reply မရှိတော့ပါ။\n🔑 {keyword}"
        )
        context.chat_data["dt_sessions"].pop(str(prompt_id), None)
        return

    pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, pages - 1))
    selected = items[page * per_page:(page + 1) * per_page]

    keyboard = []

    for item in selected:
        kind = item["kind"]
        item_id = item["id"]

        if kind == "T":
            label = "📝 " + str(item["preview"]).replace("\n", " ")[:35]
        else:
            label = "📦 " + str(item.get("file_type") or "Media")

        keyboard.append([
            InlineKeyboardButton(
                label,
                callback_data=f"dt:del:{prompt_id}:{kind}:{item_id}:{page}", style="danger"
            )
        ])

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Previous",
                callback_data=f"dt:one:{prompt_id}:{page - 1}", style="primary"
            )
        )

    if page < pages - 1:
        navigation.append(
            InlineKeyboardButton(
                "Next ➡️",
                callback_data=f"dt:one:{prompt_id}:{page + 1}", style="primary"
            )
        )

    if navigation:
        keyboard.append(navigation)

    keyboard.append([
        InlineKeyboardButton(
            "↩️ Back",
            callback_data=f"dt:back:{prompt_id}", style="primary"
        )
    ])

    await query.edit_message_text(
        f"📋 DELETE ONE\n\n"
        f"🔑 Keyword: {keyword}\n"
        f"📦 Total: {total}\n"
        f"📄 Page: {page + 1}/{pages}\n\n"
        f"ဖျက်လိုသော Reply ကို ရွေးပါ။",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def dt_callback(update, context):
    query = update.callback_query

    if not await is_owner_or_group_admin(update, context):
        await query.answer(
            "👑 Owner / Group Admin Only",
            show_alert=True
        )
        return

    await query.answer()

    parts = query.data.split(":")
    action = parts[1]
    prompt_id = int(parts[2])

    sessions = context.chat_data.get("dt_sessions", {})
    keyword = sessions.get(str(prompt_id))

    if not keyword:
        await query.edit_message_text(
            "⚠️ ဒီ Delete Session သက်တမ်းကုန်ပါပြီ။"
        )
        return

    if action == "all":
        count = delete_keyword(keyword)
        sessions.pop(str(prompt_id), None)

        await query.edit_message_text(
            f"✅ Delete All ပြီးပါပြီ။\n"
            f"🔑 Keyword: {keyword}\n"
            f"🗑 Deleted: {count}"
        )
        return

    if action == "one":
        page = int(parts[3])
        await dt_render_list(query, context, prompt_id, page)
        return

    if action == "del":
        kind = parts[3]
        item_id = int(parts[4])
        page = int(parts[5])

        deleted = delete_reply_item(kind, item_id)

        if deleted:
            await query.answer("✅ Reply ဖျက်ပြီးပါပြီ။", show_alert=False)

        await dt_render_list(query, context, prompt_id, page)
        return

    if action == "back":
        items = get_reply_items(keyword)

        await query.edit_message_text(
            f"🗑 DELETE REPLY MENU\n\n"
            f"🔑 Keyword: {keyword}\n"
            f"📦 Total Replies: {len(items)}\n\n"
            f"ဖျက်မည့်ပုံစံကို ရွေးပါ။",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "🗑 1. Delete All",
                        callback_data=f"dt:all:{prompt_id}", style="danger"
                    )
                ],
                [
                    InlineKeyboardButton(
                        "📋 2. Delete One",
                        callback_data=f"dt:one:{prompt_id}:0", style="primary"
                    )
                ]
            ])
        )


async def setwelcome_command(update, context):
    if not is_owner(update):
        return

    from database import connect

    message = update.effective_message
    source = message.reply_to_message

    if not source:
        await message.reply_text(
            "⚠️ Welcome အဖြစ်ထားမဲ့ မူရင်း Message ကို Reply လုပ်ပြီး /setwelcome ပို့ပါ။"
        )
        return

    if source.text:
        welcome_html = source.text_html_urled
        welcome_kind = "text"
    elif source.caption:
        welcome_html = source.caption_html_urled
        welcome_kind = "caption"
    else:
        welcome_html = ""
        welcome_kind = "media"

    with connect() as db:
        values = {
            "welcome_chat_id": str(source.chat_id),
            "welcome_message_id": str(source.message_id),
            "welcome_html": welcome_html or "",
            "welcome_kind": welcome_kind,
        }
        for name, value in values.items():
            db.execute(
                "INSERT OR REPLACE INTO settings(name, value) VALUES(?, ?)",
                (name, value)
            )

        db.execute(
            "DELETE FROM settings WHERE name IN (?, ?)",
            ("welcome_text", "welcome_entities")
        )

    await message.reply_text(
        "✅ မူရင်း Welcome Message ID နဲ့ Formatting သိမ်းပြီးပါပြီ။"
    )
