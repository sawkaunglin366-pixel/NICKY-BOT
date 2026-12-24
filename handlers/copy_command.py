from telegram.ext import MessageHandler, filters
from telegram.error import TelegramError
from html import escape
import re


def is_copy(text):
    if not text:
        return False
    first = text.splitlines()[0].strip()
    return bool(re.fullmatch(r"/copy(?:@\w+)?", first, re.I))


def clean_text(text):
    if not text:
        return ""
    lines = text.splitlines()
    return "\n".join(lines[1:]).strip()


def format_text(text):
    return "\n".join(
        f"<code>{escape(line)}</code>" if line.strip() else ""
        for line in text.split("\n")
    )


async def send_text(message, text):
    if not text:
        return

    current = ""

    for line in text.splitlines(keepends=True):
        if len((current + line).encode("utf-16-le")) // 2 > 3900:
            if current:
                await message.reply_text(
                    format_text(current),
                    parse_mode="HTML"
                )
            current = line
        else:
            current += line

    if current:
        await message.reply_text(
            format_text(current),
            parse_mode="HTML"
        )


async def send_media(bot, source, caption):
    formatted = format_text(caption)

    if len(formatted.encode("utf-16-le")) // 2 <= 1024:
        await bot.copy_message(
            chat_id=source.chat_id,
            from_chat_id=source.chat_id,
            message_id=source.message_id,
            caption=formatted or None,
            parse_mode="HTML" if formatted else None
        )
    else:
        await bot.copy_message(
            chat_id=source.chat_id,
            from_chat_id=source.chat_id,
            message_id=source.message_id
        )
        await bot.send_message(
            chat_id=source.chat_id,
            text=formatted,
            parse_mode="HTML"
        )


async def copy_handler(update, context):
    message = update.effective_message
    if not message:
        return

    try:
        # Text သက်သက်: /copy + စာသား
        if message.text and is_copy(message.text):
            text = clean_text(message.text)

            if text:
                await send_text(message, text)
                return

            # /copy တစ်ခုတည်းဆို Reply ကိုယူမယ်
            source = message.reply_to_message
            if not source:
                return

            if source.text:
                await send_text(message, source.text)
            elif source.caption:
                await send_media(context.bot, source, source.caption)
            else:
                await send_media(context.bot, source, "")
            return

        # Media Caption: /copy + စာသား
        if message.caption and is_copy(message.caption):
            caption = clean_text(message.caption)
            await send_media(context.bot, message, caption)
            return

    except TelegramError as e:
        print("COPY ERROR:", e)
        await message.reply_text(
            f"❌ Copy မအောင်မြင်ပါ။ {str(e)[:200]}"
        )


def register_copy_handler(app):
    app.add_handler(
        MessageHandler(filters.ALL, copy_handler),
        group=-1
    )
