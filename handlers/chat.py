import logging
import asyncio

from telegram import (
    Update, MessageEntity, InlineKeyboardButton,
    InlineKeyboardMarkup, WebAppInfo, CopyTextButton,
    SwitchInlineQueryChosenChat,
)
from telegram.error import BadRequest
from telegram.ext import ContextTypes, MessageHandler, filters

from handlers.profile_watch import check_profile_changes
from handlers.sticker_replies import send_emoji_sticker_reply, send_random_sticker_reply


from database import (
    connect,
    find_matching_keywords,
    get_next_reply_item,
    save_user,
    count_user_message,
    count_group_message,
    record_group_user_message,
    record_group_message_activity,
    add_log,
    setting_enabled,
    get_setting,
)

logger = logging.getLogger(__name__)

_processed_updates = set()
_processed_lock = asyncio.Lock()
_reply_locks = {}

def get_reply_lock(chat_id):
    if chat_id not in _reply_locks:
        _reply_locks[chat_id] = asyncio.Lock()
    return _reply_locks[chat_id]

_bad_media_items = set()



def build_reply_keyboard(buttons, kind, item_id):
    if not buttons:
        return None

    rows = []
    for index, item in enumerate(buttons):
        label = item.get("text")
        value = item.get("value", "")
        style = item.get("style", "primary")
        button_type = item.get("type")

        if not label:
            continue

        if button_type == "url":
            button = InlineKeyboardButton(label, url=value, style=style)
        elif button_type == "callback":
            button = InlineKeyboardButton(
                label,
                callback_data=f"nicky_reply:{kind}:{item_id}:{index}",
                style=style,
            )
        elif button_type == "web_app":
            button = InlineKeyboardButton(
                label, web_app=WebAppInfo(url=value), style=style
            )
        elif button_type == "switch_inline_query":
            button = InlineKeyboardButton(
                label, switch_inline_query=value, style=style
            )
        elif button_type == "switch_inline_query_current_chat":
            button = InlineKeyboardButton(
                label, switch_inline_query_current_chat=value, style=style
            )
        elif button_type == "switch_inline_query_chosen_chat":
            button = InlineKeyboardButton(
                label,
                switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
                    query=value,
                    allow_user_chats=True,
                    allow_bot_chats=True,
                    allow_group_chats=True,
                    allow_channel_chats=True,
                ),
                style=style,
            )
        elif button_type == "copy_text":
            button = InlineKeyboardButton(
                label, copy_text=CopyTextButton(text=value), style=style
            )
        else:
            continue

        rows.append([button])

    return InlineKeyboardMarkup(rows) if rows else None


async def reply_button_callback(update, context):
    query = update.callback_query
    if not query:
        return

    try:
        _, kind, item_id, index = query.data.split(":")
        if kind not in ("text", "media"):
            raise ValueError("Invalid kind")

        table = "memories" if kind == "text" else "media_replies"
        with connect() as db:
            row = db.execute(
                f"SELECT buttons_json FROM {table} WHERE id = ?",
                (int(item_id),),
            ).fetchone()

        if not row:
            raise ValueError("Missing reply")

        import json
        buttons = json.loads(row["buttons_json"] or "[]")
        button = buttons[int(index)]

        if button.get("type") != "callback":
            raise ValueError("Invalid callback")

        await query.answer(str(button.get("value", ""))[:200], show_alert=True)
    except Exception:
        await query.answer("ဒီ Button ကို အသုံးပြု၍မရပါ။", show_alert=True)


async def chat_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not message or not chat:
        return

    is_anonymous_group = (
        chat.type in ("group", "supergroup")
        and message.sender_chat is not None
        and message.sender_chat.id == chat.id
    )

    if not user and not is_anonymous_group:
        return

    if user and user.is_bot and not is_anonymous_group:
        return

    # .roff လုပ်ထားသော Group တွင် Typing မပြပါ။
    show_typing = True
    if chat.type in ("group", "supergroup"):
        show_typing = (
            get_setting(f"group_reply:{chat.id}", "1") == "1"
        )

    if show_typing:
        try:
            await context.bot.send_chat_action(
                chat_id=chat.id,
                action="typing",
            )
        except Exception:
            logger.debug("Typing action unavailable", exc_info=True)

    async with _processed_lock:
        if update.update_id in _processed_updates:
            return

        _processed_updates.add(update.update_id)

        if len(_processed_updates) > 4096:
            _processed_updates.clear()
            _processed_updates.add(update.update_id)

    try:
        if chat.type == "private":
            save_user(user, private_chat=True)
        elif chat.type in ("group", "supergroup"):
            if not is_anonymous_group and user:
                await check_profile_changes(context.bot, chat, user)
                save_user(user, private_chat=False)

            count_group_message(chat.id)
            if user and not is_anonymous_group:
                record_group_user_message(chat.id, user)
                from datetime import datetime
                from zoneinfo import ZoneInfo
                record_group_message_activity(
                    chat.id,
                    user,
                    message,
                    datetime.now(ZoneInfo('Asia/Yangon')).date().isoformat()
                )
        else:
            return

        if user and not is_anonymous_group:
            count_user_message(user.id)

        # Incoming Sticker Reply (independent group setting)
        if getattr(message, "sticker", None):
            if (
                chat.type in ("group", "supergroup")
                and get_setting(f"group_sticker_reply:{chat.id}", "1") != "1"
            ):
                return
            await send_random_sticker_reply(context.bot, message)
            return

        text = (message.text or message.caption or '').strip()
        if not text or text.startswith("/"):
            return

        if not setting_enabled("auto_reply"):
            return

        # Emoji Sticker Reply has its own group toggle.
        sticker_allowed = True
        if chat.type in ("group", "supergroup"):
            sticker_allowed = (
                get_setting(f"group_sticker_reply:{chat.id}", "1") == "1"
            )

        if sticker_allowed:
            if await send_emoji_sticker_reply(context.bot, message, text):
                return

        if chat.type == "private" and not setting_enabled("private_reply"):
            return

        if chat.type in ("group", "supergroup"):
            if not setting_enabled("group_reply"):
                return
            if get_setting(f"group_reply:{chat.id}", "1") != "1":
                return

        # Exact Match + English Case Insensitive
        keyword = None
        with connect() as db:
            rows = db.execute("""
                SELECT keyword FROM memories
                UNION
                SELECT keyword FROM media_replies
            """).fetchall()
            keyword = next((
                row[0] for row in rows
                if row[0] and row[0].casefold() == text.casefold()
            ), None)

        if keyword is None:
            return

        async with get_reply_lock(chat.id):
            # ပျက်နေသော Media များကို ကျော်ပြီး နောက် Reply ကိုရှာမည်။
            for _ in range(1000):
                selected = get_next_reply_item(keyword)

                if not selected:
                    return

                item_key = (selected["kind"], selected["id"])

                if item_key in _bad_media_items:
                    continue

                try:
                    reply_markup = build_reply_keyboard(
                    selected.get("buttons"),
                    selected["kind"],
                    selected["id"],
                )
                    if selected["kind"] == "text":
                        entities = [
                            MessageEntity.de_json(item, context.bot)
                            for item in (selected.get("entities") or [])
                        ]
                        await message.reply_text(
                            selected["reply"],
                            entities=entities or None,
                            reply_to_message_id=message.message_id,
                    reply_markup=reply_markup,
                        )
                    else:
                        from pathlib import Path

                        local_path = selected.get("local_path")
                        file_type = selected.get("file_type")
                        file_id = selected.get("file_id")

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

                        if not sender:
                            raise ValueError(
                                f"Unsupported media type: {file_type}"
                            )

                        kwargs = {
                            "chat_id": chat.id,
                            "reply_to_message_id": message.message_id,
                    "reply_markup": reply_markup,
                        }

                        if selected.get("caption") and file_type not in (
                            "sticker", "video_note"
                        ):
                            kwargs["caption"] = selected["caption"]
                            caption_entities = [
                                MessageEntity.de_json(item, context.bot)
                                for item in (
                                    selected.get("caption_entities") or []
                                )
                            ]
                            if caption_entities:
                                kwargs["caption_entities"] = caption_entities

                        if local_path and Path(local_path).is_file():
                            with open(local_path, "rb") as media_file:
                                kwargs[file_type] = media_file
                                await sender(**kwargs)

                        elif file_type == "document" and file_id:
                            kwargs["document"] = file_id
                            await context.bot.send_document(**kwargs)

                        else:
                            raise FileNotFoundError(
                                f"Local media file missing: {local_path}"
                            )

                    if user and not is_anonymous_group:
                        add_log(
                            user.id,
                            chat.id,
                            "AUTO_REPLY",
                            f"Keyword: {keyword}",
                        )
                    return

                except BadRequest as error:
                    if (
                        selected["kind"] == "media"
                        and "Message to copy not found" in str(error)
                    ):
                        _bad_media_items.add(item_key)
                        logger.warning(
                            "Skipping unavailable media for %r",
                            keyword,
                        )
                        continue

                    logger.warning(
                        "Reply failed for %r: %s",
                        keyword,
                        error,
                    )
                    return

                except Exception:
                    logger.exception(
                        "Reply sending error for %r",
                        keyword,
                    )
                    return

    except Exception:
        logger.exception("Chat handler error")


def register_chat_handlers(app):
    from telegram.ext import CallbackQueryHandler
    app.add_handler(
        CallbackQueryHandler(
            reply_button_callback,
            pattern=r"^nicky_reply:",
        )
    )

    app.add_handler(
        MessageHandler(filters.ALL & ~filters.COMMAND, chat_handler)
    )
