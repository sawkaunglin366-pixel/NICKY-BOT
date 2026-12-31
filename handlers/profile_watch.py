import asyncio
import html
import logging

from telegram.constants import ChatMemberStatus
from database import connect

logger = logging.getLogger(__name__)

async def _delete_profile_notification(message):
    try:
        await asyncio.sleep(30)
        await message.delete()
    except Exception:
        logger.debug("Profile notification auto-delete failed", exc_info=True)



_table_ready = False
POLL_INTERVAL = 300

_profile_locks = {}
_profile_locks_guard = asyncio.Lock()


def ensure_profile_table():
    global _table_ready

    if _table_ready:
        return

    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_member_profiles (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                first_name TEXT,
                last_name TEXT,
                username TEXT,
                photo_unique_id TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(chat_id, user_id)
            )
        """)

    _table_ready = True


async def check_profile_changes(bot, chat, user):
    if not chat or chat.type not in ("group", "supergroup"):
        return

    if not user or user.is_bot:
        return

    key = (chat.id, user.id)

    async with _profile_locks_guard:
        lock = _profile_locks.setdefault(key, asyncio.Lock())

    async with lock:
        await _check_profile_changes(bot, chat, user)


async def _check_profile_changes(bot, chat, user):
    try:
        ensure_profile_table()

        # Notification မပို့ခင် User က ဒီ Group ထဲမှာ
        # တကယ်ရှိနေသေးကြောင်း အတည်ပြုမယ်။
        member = await bot.get_chat_member(
            chat_id=chat.id,
            user_id=user.id,
        )

        if member.status in (
            ChatMemberStatus.LEFT,
            ChatMemberStatus.BANNED,
        ):
            with connect() as db:
                db.execute("""
                    DELETE FROM group_member_profiles
                    WHERE chat_id = ? AND user_id = ?
                """, (chat.id, user.id))
            return

        user = member.user

        if not user or user.is_bot:
            return

        key = (chat.id, user.id)

        with connect() as db:
            old = db.execute("""
                SELECT first_name, last_name, username, photo_unique_id
                FROM group_member_profiles
                WHERE chat_id = ? AND user_id = ?
            """, key).fetchone()

        first = user.first_name or ""
        last = user.last_name or ""
        username = user.username or ""

        # First registration: Baseline သာသိမ်းမယ်။
        if old is None:
            photo_id = None

            try:
                photos = await bot.get_user_profile_photos(
                    user_id=user.id,
                    limit=1,
                )
                if photos.photos and photos.photos[0]:
                    photo_id = photos.photos[0][-1].file_unique_id
            except Exception:
                logger.debug("Initial photo check failed", exc_info=True)

            with connect() as db:
                db.execute("""
                    INSERT OR IGNORE INTO group_member_profiles (
                        chat_id, user_id, first_name,
                        last_name, username, photo_unique_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    chat.id, user.id, first, last,
                    username, photo_id,
                ))
            return

        old_name = " ".join(
            x for x in (
                old["first_name"] or "",
                old["last_name"] or "",
            ) if x
        )

        new_name = " ".join(
            x for x in (first, last) if x
        )

        old_username = old["username"] or ""

        changes = []

        if old_name != new_name:
            changes.append(
                "• Display Name ပြောင်းလဲသွားပါတယ်\n"
                f"Old: {html.escape(old_name or 'မရှိ')}\n"
                f"New: {html.escape(new_name or 'မရှိ')}"
            )

        if old_username != username:
            changes.append(
                "• Username ပြောင်းလဲသွားပါတယ်\n"
                f"Old: {html.escape('@' + old_username if old_username else 'မရှိ')}\n"
                f"New: {html.escape('@' + username if username else 'မရှိ')}"
            )

        photo_checked = False
        photo_id = old["photo_unique_id"]
        photo_file_id = None

        try:
            photos = await bot.get_user_profile_photos(
                user_id=user.id,
                limit=1,
            )

            if photos.photos and photos.photos[0]:
                photo_file = photos.photos[0][-1]
                photo_id = photo_file.file_unique_id
                photo_file_id = photo_file.file_id
            else:
                photo_id = None

            photo_checked = True

        except Exception:
            logger.debug("Profile photo check failed", exc_info=True)

        photo_changed = (
            photo_checked
            and old["photo_unique_id"] != photo_id
        )

        if photo_changed:
            changes.append("• Profile Photo ပြောင်းလဲသွားပါတယ်")

        with connect() as db:
            db.execute("""
                UPDATE group_member_profiles
                SET first_name = ?,
                    last_name = ?,
                    username = ?,
                    photo_unique_id = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE chat_id = ? AND user_id = ?
            """, (
                first,
                last,
                username,
                photo_id if photo_checked else old["photo_unique_id"],
                chat.id,
                user.id,
            ))

        if not changes:
            return

        mention = (
            f'<a href="tg://user?id={user.id}">'
            f'{html.escape(user.full_name)}</a>'
        )

        text = (
            "<blockquote>"
            f"👤 {mention}\n\n"
            + "\n".join(changes)
            + "</blockquote>"
        )

        if photo_changed and photo_file_id:
            sent_message = await bot.send_photo(
                chat_id=chat.id,
                photo=photo_file_id,
                caption=text,
                parse_mode="HTML",
            )
        else:
            sent_message = await bot.send_message(
                chat_id=chat.id,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )

        asyncio.create_task(_delete_profile_notification(sent_message))

    except Exception:
        logger.exception("Profile watch error")


async def profile_polling_loop(application):
    bot = application.bot

    logger.info("PROFILE WATCH BACKGROUND POLLING: STARTED")

    while True:
        try:
            ensure_profile_table()

            with connect() as db:
                rows = db.execute("""
                    SELECT chat_id, user_id
                    FROM group_member_profiles
                    ORDER BY chat_id
                """).fetchall()

            chat_cache = {}

            for row in rows:
                chat_id = row["chat_id"]
                user_id = row["user_id"]

                try:
                    if chat_id not in chat_cache:
                        chat_cache[chat_id] = await bot.get_chat(chat_id)

                    chat = chat_cache[chat_id]

                    member = await bot.get_chat_member(
                        chat_id=chat_id,
                        user_id=user_id,
                    )

                    if member.status in (
                        ChatMemberStatus.LEFT,
                        ChatMemberStatus.BANNED,
                    ):
                        with connect() as db:
                            db.execute("""
                                DELETE FROM group_member_profiles
                                WHERE chat_id = ? AND user_id = ?
                            """, (chat_id, user_id))
                        continue

                    await check_profile_changes(
                        bot, chat, member.user
                    )

                    await asyncio.sleep(0.1)

                except Exception:
                    logger.debug(
                        "Profile polling failed for chat=%s user=%s",
                        chat_id,
                        user_id,
                        exc_info=True,
                    )

        except asyncio.CancelledError:
            logger.info("PROFILE WATCH POLLING: STOPPED")
            raise

        except Exception:
            logger.exception("Profile polling loop error")

        await asyncio.sleep(POLL_INTERVAL)
