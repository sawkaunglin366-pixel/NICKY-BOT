import asyncio
import logging
import random
import unicodedata

logger = logging.getLogger(__name__)

STICKER_PACKS = [
    "Yam1356633",
    "Moodsix_by_moe_sticker_bot",
    "fucking_english3",
    "a_hla_lyy_loh_pl_kaw_by_TgEmojis_bot",
    "ASHER_X_1",
    "vid_stckr_6457701691_by_my_stckers_bot",
    "vid_stckr_6779366869_by_my_stckers_bot",
]

_stickers = []
_loaded = False
_load_lock = asyncio.Lock()


def _is_emoji_base(ch):
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x2300 <= cp <= 0x23FF
        or 0x2B00 <= cp <= 0x2BFF
        or 0x1F1E6 <= cp <= 0x1F1FF
    )


def extract_emojis(text):
    found = []
    i = 0

    while i < len(text):
        ch = text[i]

        if not _is_emoji_base(ch):
            i += 1
            continue

        token = ch
        i += 1

        # Regional-indicator flags
        if 0x1F1E6 <= ord(ch) <= 0x1F1FF:
            if i < len(text) and 0x1F1E6 <= ord(text[i]) <= 0x1F1FF:
                token += text[i]
                i += 1

        while i < len(text):
            cp = ord(text[i])

            # Variation selectors, skin tones, keycap
            if cp in (0xFE0E, 0xFE0F, 0x20E3) or 0x1F3FB <= cp <= 0x1F3FF:
                token += text[i]
                i += 1
                continue

            # Joined emoji sequence
            if cp == 0x200D and i + 1 < len(text):
                token += text[i] + text[i + 1]
                i += 2
                continue

            break

        if token not in found:
            found.append(token)

    return found


async def load_sticker_packs(bot):
    global _loaded, _stickers

    if _loaded:
        return _stickers

    async with _load_lock:
        if _loaded:
            return _stickers

        collected = []

        for pack_name in STICKER_PACKS:
            try:
                sticker_set = await bot.get_sticker_set(pack_name)

                for sticker in sticker_set.stickers:
                    file_id = getattr(sticker, "file_id", None)
                    if not file_id:
                        continue

                    collected.append({
                        "file_id": file_id,
                        "emoji": getattr(sticker, "emoji", None),
                        "pack": pack_name,
                    })

                logger.info(
                    "Sticker pack loaded: %s (%d stickers)",
                    pack_name,
                    len(sticker_set.stickers),
                )

            except Exception:
                logger.exception("Could not load sticker pack: %s", pack_name)

        _stickers = collected
        _loaded = True

        logger.info("STICKER REPLY SYSTEM READY: %d stickers", len(_stickers))
        return _stickers


async def send_emoji_sticker_reply(bot, message, text):
    emojis = extract_emojis(text)

    if not emojis:
        return False

    stickers = await load_sticker_packs(bot)

    if not stickers:
        return False

    emoji_set = set(emojis)

    matched = [
        item for item in stickers
        if item.get("emoji") in emoji_set
    ]

    # No matching emoji sticker: choose from all loaded packs.
    pool = matched if matched else stickers

    selected = random.choice(pool)

    try:
        await bot.send_sticker(
            chat_id=message.chat_id,
            sticker=selected["file_id"],
            reply_to_message_id=message.message_id,
        )

        logger.info(
            "Sticker sent: pack=%s emoji=%s matched=%s",
            selected["pack"],
            selected.get("emoji"),
            bool(matched),
        )
        return True

    except Exception:
        logger.exception("Sticker reply sending failed")
        return False


async def send_random_sticker_reply(bot, message):
    """Reply to an incoming Telegram sticker with a random pack sticker."""
    stickers = await load_sticker_packs(bot)

    if not stickers:
        logger.warning("Sticker reply skipped: no stickers available")
        return False

    selected = random.choice(stickers)

    try:
        await bot.send_sticker(
            chat_id=message.chat_id,
            sticker=selected["file_id"],
            reply_to_message_id=message.message_id,
        )
        logger.info(
            "Incoming sticker reply sent: pack=%s",
            selected["pack"],
        )
        return True
    except Exception:
        logger.exception("Incoming sticker reply failed")
        return False
