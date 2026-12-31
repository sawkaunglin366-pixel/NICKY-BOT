import asyncio
import logging

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.error import RetryAfter
from telegram.ext import (
    ContextTypes,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)

from config import OWNER_ID
from database import connect

logger = logging.getLogger(__name__)

ALBUM_CACHE = {}


def is_owner(update):
    user = update.effective_user
    return bool(user and user.id == OWNER_ID)


def is_private_owner(update):
    return (
        is_owner(update)
        and update.effective_chat
        and update.effective_chat.type == "private"
    )


def get_targets():
    with connect() as db:
        groups = db.execute(
            "SELECT chat_id FROM groups"
        ).fetchall()

        users = db.execute(
            "SELECT user_id FROM users WHERE private_chat = 1"
        ).fetchall()

    return (
        [row["chat_id"] for row in groups],
        [row["user_id"] for row in users],
    )


async def collect_album(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user

    if not message or not user or user.id != OWNER_ID:
        return

    group_id = message.media_group_id
    if not group_id:
        return

    key = (message.chat_id, group_id)

    if key not in ALBUM_CACHE:
        ALBUM_CACHE[key] = {
            "normal": [],
            "channel": [],
            "forward": [],
        }

    item = (message.chat_id, message.message_id)

    if item not in ALBUM_CACHE[key]["normal"]:
        ALBUM_CACHE[key]["normal"].append(item)

    origin = getattr(message, "forward_origin", None)

    if origin and item not in ALBUM_CACHE[key]["forward"]:
        ALBUM_CACHE[key]["forward"].append(item)

    if origin and getattr(origin, "type", None) == "channel":
        source_chat = getattr(origin, "chat", None)
        source_message_id = getattr(origin, "message_id", None)

        if source_chat and source_message_id:
            channel_item = (source_chat.id, source_message_id)

            if channel_item not in ALBUM_CACHE[key]["channel"]:
                ALBUM_CACHE[key]["channel"].append(channel_item)

    while len(ALBUM_CACHE) > 200:
        ALBUM_CACHE.pop(next(iter(ALBUM_CACHE)))


def get_album_source(message, forward=False):
    group_id = message.media_group_id

    if not forward:
        if not group_id:
            return [(message.chat_id, message.message_id)]

        album = ALBUM_CACHE.get((message.chat_id, group_id))
        if not album:
            return []

        return sorted(album["normal"], key=lambda x: x[1])

    origin = getattr(message, "forward_origin", None)

    if not origin:
        return []

    if not group_id:
        return [(message.chat_id, message.message_id)]

    album = ALBUM_CACHE.get((message.chat_id, group_id))

    if not album:
        return [(message.chat_id, message.message_id)]

    return sorted(album["normal"], key=lambda x: x[1])


async def send_with_retry(send_function):
    for attempt in range(3):
        try:
            await send_function()
            return True

        except RetryAfter as error:
            wait_time = float(error.retry_after) + 1
            logger.warning(
                "Broadcast rate limited. Waiting %.1fs",
                wait_time,
            )
            await asyncio.sleep(wait_time)

        except Exception as error:
            logger.warning("Send failed: %s", error)
            return False

    return False


async def broadcast(
    update,
    context,
    sources,
    forward=False,
    keyboard=None,
):
    if not is_owner(update):
        return

    if not sources:
        return

    groups, users = get_targets()

    group_sent = 0
    user_sent = 0
    failed = 0

    status = await update.effective_message.reply_text(
        "📢 Ads Broadcast စတင်နေပါပြီ..."
    )

    source_chat = sources[0][0]
    message_ids = [item[1] for item in sources]

    semaphore = asyncio.Semaphore(8)

    async def deliver(target_id, target_type):
        nonlocal group_sent, user_sent, failed

        async def send():
            if len(message_ids) > 1:
                if forward:
                    await context.bot.forward_messages(
                        chat_id=target_id,
                        from_chat_id=source_chat,
                        message_ids=message_ids,
                    )
                else:
                    await context.bot.copy_messages(
                        chat_id=target_id,
                        from_chat_id=source_chat,
                        message_ids=message_ids,
                    )

                if keyboard:
                    await context.bot.send_message(
                        chat_id=target_id,
                        text="🔗",
                        reply_markup=keyboard,
                    )

            else:
                if forward:
                    await context.bot.forward_message(
                        chat_id=target_id,
                        from_chat_id=source_chat,
                        message_id=message_ids[0],
                    )

                    if keyboard:
                        await context.bot.send_message(
                            chat_id=target_id,
                            text="🔗",
                            reply_markup=keyboard,
                        )

                else:
                    await context.bot.copy_message(
                        chat_id=target_id,
                        from_chat_id=source_chat,
                        message_id=message_ids[0],
                        reply_markup=keyboard,
                    )

        async with semaphore:
            success = await send_with_retry(send)

        if success:
            if target_type == "group":
                group_sent += 1
            else:
                user_sent += 1
        else:
            failed += 1

    tasks = (
        [deliver(chat_id, "group") for chat_id in groups]
        + [deliver(user_id, "private") for user_id in users]
    )

    await asyncio.gather(*tasks, return_exceptions=True)

    total_sent = group_sent + user_sent
    total_targets = len(groups) + len(users)

    await status.edit_text(
        "<blockquote><b>✅ Broadcast ပြီးပါပြီ။</b>\n"
        f"👤 Users: {user_sent}/{len(users)}\n"
        f"👥 Groups: {group_sent}/{len(groups)}\n"
        f"📊 စုစုပေါင်း: {total_sent}/{total_targets}</blockquote>",
        parse_mode="HTML",
    )


async def ads_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message

    if not is_owner(update):
        await message.reply_text("👑 OWNER ONLY")
        return

    replied = message.reply_to_message

    if not replied:
        await message.reply_text(
            "⚠️ ကြော်ငြာ Album သို့မဟုတ် Message ကို Reply ထောက်ပြီး /ads သုံးပါ။"
        )
        return

    sources = get_album_source(replied, forward=False)

    if not sources:
        await message.reply_text(
            "⚠️ Album Message များကို မတွေ့ပါ။ Album ကို Bot ဆီပြန်ပို့ပြီး /ads သုံးပါ။"
        )
        return

    await broadcast(update, context, sources)

    if replied.media_group_id:
        ALBUM_CACHE.pop((replied.chat_id, replied.media_group_id), None)


async def adsfor_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message

    if not is_owner(update):
        await message.reply_text("👑 OWNER ONLY")
        return

    replied = message.reply_to_message

    if not replied:
        await message.reply_text(
            "⚠️ Forward လုပ်ချင်တဲ့ Message ကို Reply ထောက်ပြီး /adsfor သုံးပါ။"
        )
        return

    group_id = getattr(replied, "media_group_id", None)

    if group_id:
        album = ALBUM_CACHE.get((replied.chat_id, group_id))

        sources = (
            sorted(set(album["normal"]), key=lambda item: item[1])
            if album
            else [(replied.chat_id, replied.message_id)]
        )
    else:
        sources = [(replied.chat_id, replied.message_id)]

    await broadcast(update, context, sources, forward=True)

    if group_id:
        ALBUM_CACHE.pop((replied.chat_id, group_id), None)


# ---------------- ADS WITH BUTTONS ----------------

def adsbu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "➕ Add Button",
                callback_data="adsbu:add", style="success",
            )
        ],
        [
            InlineKeyboardButton(
                "👁 Preview",
                callback_data="adsbu:preview", style="primary",
            ),
            InlineKeyboardButton(
                "🚀 Publish Ads",
                callback_data="adsbu:publish", style="success",
            ),
        ],
        [
            InlineKeyboardButton(
                "❌ Cancel",
                callback_data="adsbu:cancel", style="danger",
            )
        ],
    ])


def make_ad_buttons(buttons):
    rows = []

    for item in buttons:
        name = item["name"].strip().lower()
        url = item["url"].strip().lower()

        danger_words = (
            "cancel", "remove", "delete", "close",
            "ဖျက်", "ပယ်", "ပိတ်",
        )
        success_words = (
            "join", "subscribe", "channel", "group",
            "ဝင်ရန်", "ဝင်ပါ",
        )

        if any(word in name for word in danger_words):
            style = "danger"
        elif (
            any(word in name for word in success_words)
            or "t.me/+" in url
            or "t.me/joinchat/" in url
        ):
            style = "success"
        else:
            style = "primary"

        rows.append([
            InlineKeyboardButton(
                item["name"],
                url=item["url"],
                style=style,
            )
        ])

    return InlineKeyboardMarkup(rows)


async def adsbu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message

    if not is_private_owner(update):
        if message:
            await message.reply_text(
                "⚠️ /adsbu ကို Owner ရဲ့ Bot Private Chat မှာပဲ အသုံးပြုနိုင်ပါတယ်။"
            )
        return

    replied = message.reply_to_message

    if not replied:
        await message.reply_text(
            "⚠️ ကြော်ငြာ Message ကို Reply ထောက်ပြီး /adsbu သုံးပါ။"
        )
        return

    sources = get_album_source(replied, forward=False)

    if not sources:
        await message.reply_text(
            "⚠️ Album ကို Bot ဆီပြန်ပို့ပြီး /adsbu သုံးပါ။"
        )
        return

    context.user_data["adsbu"] = {
        "sources": sources,
        "buttons": [],
        "step": "name",
        "source_chat": replied.chat_id,
        "source_message_id": replied.message_id,
    }

    await message.reply_text(
        "🔘 Button Name ပို့ပါ။\n\n"
        "Button Name ကို တစ်ခုချင်းစီ ပို့ပေးပါ။",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data="adsbu:cancel", style="danger",
                )
            ]
        ]),
    )


async def adsbu_text_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_private_owner(update):
        return

    data = context.user_data.get("adsbu")
    if not data:
        return

    message = update.effective_message

    if data["step"] == "name":
        original_name = message.text or message.caption or ""

        if not original_name.strip():
            return

        if len(original_name.strip()) > 64:
            await message.reply_text(
                "⚠️ Button Name ကို စာလုံး ၆၄ လုံးအောက် ထည့်ပါ။"
            )
            return

        data["pending_name"] = original_name
        data["pending_name_chat_id"] = message.chat_id
        data["pending_name_message_id"] = message.message_id
        data["step"] = "url"

        await message.reply_text("🔗 Button URL ပို့ပါ။")
        return

    if data["step"] == "url":
        url = (message.text or "").strip()

        if not url.startswith(("https://", "http://")):
            await message.reply_text(
                "⚠️ URL မှန်မှန်ပို့ပါ။ https:// သို့မဟုတ် http:// နဲ့ စရပါမယ်။"
            )
            return

        if len(data["buttons"]) >= 20:
            await message.reply_text(
                "⚠️ Button အများဆုံး ၂၀ ခုသာ ထည့်နိုင်ပါတယ်။"
            )
            return

        data["buttons"].append({
            "name": data.pop("pending_name"),
            "name_chat_id": data.pop("pending_name_chat_id"),
            "name_message_id": data.pop("pending_name_message_id"),
            "url": url,
        })

        data["step"] = "menu"

        await message.reply_text(
            "✅ Button ထည့်ပြီးပါပြီ။\n"
            f"🔘 Button အရေအတွက်: {len(data['buttons'])}\n\n"
            "နောက်ထပ် Button ထည့်ရန် ➕ Add Button ကိုနှိပ်ပါ။",
            reply_markup=adsbu_keyboard(),
        )
        return


async def adsbu_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not is_private_owner(update):
        await query.answer("Owner Private Chat မှာသာ အသုံးပြုနိုင်ပါတယ်။", show_alert=True)
        return

    action = query.data.split(":", 1)[1]
    data = context.user_data.get("adsbu")

    if action == "cancel":
        context.user_data.pop("adsbu", None)
        await query.edit_message_text("❌ Ads Button ပြုလုပ်မှု ဖျက်သိမ်းပြီးပါပြီ။")
        return

    if not data:
        await query.edit_message_text(
            "⚠️ Ads Session မရှိတော့ပါ။ /adsbu ကို ပြန်စပါ။"
        )
        return

    if action == "add":
        data["step"] = "name"
        await query.edit_message_text(
            "🔘 နောက်ထပ် Button Name ပို့ပါ။"
        )
        return

    if action == "preview":
        if not data["buttons"]:
            await query.answer("Button မထည့်ရသေးပါ။", show_alert=True)
            return

        await query.edit_message_text(
            "👁 Preview ပြုလုပ်နေပါပြီ..."
        )

        sources = data["sources"]
        source_chat = sources[0][0]
        message_ids = [item[1] for item in sources]
        keyboard = make_ad_buttons(data["buttons"])

        try:
            if len(message_ids) > 1:
                await context.bot.copy_messages(
                    chat_id=query.message.chat_id,
                    from_chat_id=source_chat,
                    message_ids=message_ids,
                )
                await context.bot.send_message(
                    chat_id=query.message.chat_id,
                    text="🔘 Button Preview",
                    reply_markup=keyboard,
                )
            else:
                await context.bot.copy_message(
                    chat_id=query.message.chat_id,
                    from_chat_id=source_chat,
                    message_id=message_ids[0],
                    reply_markup=keyboard,
                )

            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="Ads Control Panel",
                reply_markup=adsbu_keyboard(),
            )

        except Exception as error:
            logger.warning("Ads preview failed: %s", error)
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ Preview မရပါ။",
                reply_markup=adsbu_keyboard(),
            )
        return

    if action == "publish":
        if not data["buttons"]:
            await query.answer("Button အရင်ထည့်ပါ။", show_alert=True)
            return

        sources = data["sources"]
        keyboard = make_ad_buttons(data["buttons"])

        context.user_data.pop("adsbu", None)

        await query.edit_message_text(
            "🚀 Ads Broadcast စတင်နေပါပြီ..."
        )

        await broadcast(
            update,
            context,
            sources,
            forward=False,
            keyboard=keyboard,
        )

        return


def register_ads_handlers(app):
    # Album cache
    app.add_handler(
        MessageHandler(
            filters.ALL & ~filters.COMMAND,
            collect_album,
        )
    )

    app.add_handler(
        CommandHandler("ads", ads_command)
    )

    app.add_handler(
        CommandHandler("adsfor", adsfor_command)
    )

    app.add_handler(
        CommandHandler("adsbu", adsbu_command)
    )

    app.add_handler(
        CallbackQueryHandler(
            adsbu_callback,
            pattern=r"^adsbu:",
        )
    )

    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
            adsbu_text_handler,
        ),
        group=-10,
    )
