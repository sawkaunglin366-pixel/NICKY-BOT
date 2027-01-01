import random
import sqlite3
import json
import shutil
from pathlib import Path

_keyword_cache = None


def invalidate_keyword_cache():
    global _keyword_cache
    _keyword_cache = None


from paths import DATA_ROOT

DB_PATH = DATA_ROOT / "data" / "memory.db"


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 15000")
    return db


def normalize(text):
    return " ".join(str(text).casefold().strip().split())


def init_db():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL,
            reply TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS memory_entities (
        memory_id INTEGER PRIMARY KEY,
        entities_json TEXT NOT NULL,
        FOREIGN KEY(memory_id) REFERENCES memories(id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_memories_keyword
        ON memories(keyword);

        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            private_chat INTEGER DEFAULT 0,
            message_count INTEGER DEFAULT 0,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS groups (
            chat_id INTEGER PRIMARY KEY,
            title TEXT,
            message_count INTEGER DEFAULT 0,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS settings (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            chat_id INTEGER,
            action TEXT,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        memory_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(memories)")
        }
        if "buttons_json" not in memory_columns:
            db.execute("ALTER TABLE memories ADD COLUMN buttons_json TEXT")

        defaults = {
            "auto_reply": "1",
            "group_reply": "1",
            "private_reply": "1",
            "anti_spam": "1",
            "anti_links": "0",
            "welcome": "1",
        }

        for name, value in defaults.items():
            db.execute(
                "INSERT OR IGNORE INTO settings(name, value) VALUES(?, ?)",
                (name, value)
            )


# ---------------- MEMORY SYSTEM ----------------

def add_memory(keyword, reply, entities=None, buttons=None, return_id=False):
    keyword = normalize(keyword)
    reply = reply.strip()

    if not keyword or not reply:
        return False

    try:
        with connect() as db:
            cursor = db.execute(
                """INSERT INTO memories(keyword, reply, buttons_json)
                   VALUES(?, ?, ?)""",
                (keyword, reply, json.dumps(buttons or [], ensure_ascii=False))
            )

            if entities:
                db.execute(
                    """INSERT INTO memory_entities(memory_id, entities_json)
                       VALUES(?, ?)""",
                    (cursor.lastrowid, json.dumps(entities))
                )

        invalidate_keyword_cache()
        return cursor.lastrowid if return_id else True

    except sqlite3.IntegrityError:
        return False


def get_memory_entities(memory_id):
    with connect() as db:
        row = db.execute(
            "SELECT entities_json FROM memory_entities WHERE memory_id = ?",
            (memory_id,)
        ).fetchone()

    if not row:
        return []

    try:
        return json.loads(row["entities_json"])
    except (TypeError, ValueError):
        return []

def delete_keyword(keyword):
    with connect() as db:
        cursor = db.execute(
            "DELETE FROM memories WHERE keyword = ?",
            (normalize(keyword),)
        )
        return cursor.rowcount


def delete_reply(keyword, reply):
    with connect() as db:
        cursor = db.execute(
            "DELETE FROM memories WHERE keyword = ? AND reply = ?",
            (normalize(keyword), reply.strip())
        )
        invalidate_keyword_cache()
        return cursor.rowcount


def edit_reply(keyword, old_reply, new_reply):
    keyword = normalize(keyword)

    if not keyword or not old_reply.strip() or not new_reply.strip():
        return False

    try:
        with connect() as db:
            cursor = db.execute(
                """UPDATE memories SET reply = ?
                WHERE keyword = ? AND reply = ?""",
                (new_reply.strip(), keyword, old_reply.strip())
            )
            return cursor.rowcount > 0
    except sqlite3.IntegrityError:
        return False


def get_replies(keyword):
    with connect() as db:
        rows = db.execute(
            "SELECT reply FROM memories WHERE keyword = ? ORDER BY id",
            (normalize(keyword),)
        ).fetchall()
    return [row["reply"] for row in rows]


def search_memory(keyword):
    with connect() as db:
        return db.execute(
            """SELECT id, keyword, reply FROM memories
            WHERE keyword = ? ORDER BY id""",
            (normalize(keyword),)
        ).fetchall()


def copy_keyword_replies(source_keyword, target_keyword):
    source_keyword = normalize(source_keyword)
    target_keyword = normalize(target_keyword)

    if not source_keyword or not target_keyword:
        return 0, 0

    if source_keyword == target_keyword:
        return 0, 0

    ensure_media_reply_table()
    text_count = 0
    media_count = 0

    with connect() as db:
        # Copy text replies, including inline buttons
        rows = db.execute(
            """SELECT id, reply, buttons_json FROM memories
               WHERE keyword = ? ORDER BY id""",
            (source_keyword,)
        ).fetchall()

        for row in rows:
            exists = db.execute(
                """SELECT 1 FROM memories
                   WHERE keyword = ? AND reply = ? LIMIT 1""",
                (target_keyword, row["reply"])
            ).fetchone()

            if exists:
                continue

            cursor = db.execute(
                """INSERT INTO memories(keyword, reply, buttons_json)
                   VALUES(?, ?, ?)""",
                (
                    target_keyword,
                    row["reply"],
                    row["buttons_json"] or "[]",
                )
            )

            entity = db.execute(
                """SELECT entities_json FROM memory_entities
                   WHERE memory_id = ?""",
                (row["id"],)
            ).fetchone()

            if entity:
                db.execute(
                    """INSERT INTO memory_entities(memory_id, entities_json)
                       VALUES(?, ?)""",
                    (cursor.lastrowid, entity["entities_json"])
                )

            text_count += 1

        # Copy media replies, including inline buttons
        media_rows = db.execute(
            """SELECT source_chat_id, source_message_id, file_type,
                      caption, caption_entities, local_path, file_id,
                      buttons_json
               FROM media_replies
               WHERE keyword = ? ORDER BY id""",
            (source_keyword,)
        ).fetchall()

        for row in media_rows:
            exists = db.execute(
                """SELECT 1 FROM media_replies
                   WHERE keyword = ?
                     AND source_chat_id = ?
                     AND source_message_id = ?
                     AND file_type = ?
                     AND COALESCE(caption, '') = COALESCE(?, '')
                     AND COALESCE(caption_entities, '') =
                         COALESCE(?, '')
                     AND COALESCE(local_path, '') = COALESCE(?, '')
                   LIMIT 1""",
                (
                    target_keyword,
                    row["source_chat_id"],
                    row["source_message_id"],
                    row["file_type"],
                    row["caption"],
                    row["caption_entities"],
                    row["local_path"],
                )
            ).fetchone()

            if exists:
                continue

            db.execute(
                """INSERT INTO media_replies(
                       keyword, source_chat_id, source_message_id,
                       file_type, caption, caption_entities,
                       local_path, file_id, buttons_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    target_keyword,
                    row["source_chat_id"],
                    row["source_message_id"],
                    row["file_type"],
                    row["caption"],
                    row["caption_entities"],
                    row["local_path"],
                    row["file_id"],
                    row["buttons_json"] or "[]",
                )
            )

            media_count += 1

    invalidate_keyword_cache()
    return text_count, media_count


def list_keywords():
    with connect() as db:
        return db.execute(
            """SELECT keyword, COUNT(*) AS reply_count
            FROM memories GROUP BY keyword ORDER BY keyword"""
        ).fetchall()


def find_matching_keywords(message):
    message = normalize(message)

    with connect() as db:
        rows = db.execute(
            "SELECT DISTINCT keyword FROM memories",
        ).fetchall()

    return sorted(
        [row["keyword"] for row in rows if row["keyword"] in message],
        key=len,
        reverse=True
    )


# ---------------- USER SYSTEM ----------------

def save_user(user, private_chat=False):
    if not user:
        return

    with connect() as db:
        db.execute("""
            INSERT INTO users(
                user_id, username, first_name, last_name, private_chat
            )
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                last_name = excluded.last_name,
                private_chat = MAX(users.private_chat, excluded.private_chat),
                last_seen = CURRENT_TIMESTAMP
        """, (
            user.id,
            user.username,
            user.first_name,
            user.last_name,
            int(private_chat)
        ))


def count_user_message(user_id):
    with connect() as db:
        db.execute("""
            UPDATE users
            SET message_count = message_count + 1,
                last_seen = CURRENT_TIMESTAMP
            WHERE user_id = ?
        """, (user_id,))


def get_user_count():
    with connect() as db:
        return db.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]


def get_users(limit=50):
    with connect() as db:
        return db.execute(
            """SELECT * FROM users
            ORDER BY last_seen DESC LIMIT ?""",
            (limit,)
        ).fetchall()


# ---------------- GROUP SYSTEM ----------------

def save_group(chat):
    if not chat:
        return

    with connect() as db:
        db.execute("""
            INSERT INTO groups(chat_id, title)
            VALUES(?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title
        """, (chat.id, chat.title or "Unknown Group"))


def remove_group(chat_id):
    with connect() as db:
        db.execute("DELETE FROM groups WHERE chat_id = ?", (chat_id,))


def count_group_message(chat_id):
    with connect() as db:
        db.execute("""
            UPDATE groups
            SET message_count = message_count + 1
            WHERE chat_id = ?
        """, (chat_id,))


def get_group_count():
    with connect() as db:
        return db.execute(
            "SELECT COUNT(*) FROM groups"
        ).fetchone()[0]


def get_groups():
    with connect() as db:
        return db.execute(
            "SELECT * FROM groups ORDER BY title"
        ).fetchall()


# ---------------- SETTINGS SYSTEM ----------------

def set_setting(name, value):
    with connect() as db:
        db.execute("""
            INSERT INTO settings(name, value)
            VALUES(?, ?)
            ON CONFLICT(name) DO UPDATE SET value = excluded.value
        """, (name, str(value)))


def get_setting(name, default=None):
    with connect() as db:
        row = db.execute(
            "SELECT value FROM settings WHERE name = ?",
            (name,)
        ).fetchone()

    return row["value"] if row else default


def setting_enabled(name):
    return get_setting(name, "0") == "1"


# ---------------- LOG SYSTEM ----------------

def add_log(user_id, chat_id, action, details=""):
    with connect() as db:
        db.execute("""
            INSERT INTO logs(user_id, chat_id, action, details)
            VALUES(?, ?, ?, ?)
        """, (user_id, chat_id, action, details))


def get_logs(limit=30):
    with connect() as db:
        return db.execute(
            "SELECT * FROM logs ORDER BY id DESC LIMIT ?",
            (limit,)
        ).fetchall()


# ---------------- STATISTICS & BACKUP ----------------

def get_stats():
    with connect() as db:
        keywords = db.execute(
            "SELECT COUNT(DISTINCT keyword) FROM memories"
        ).fetchone()[0]

        replies = db.execute(
            "SELECT COUNT(*) FROM memories"
        ).fetchone()[0]

        users = db.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        groups = db.execute(
            "SELECT COUNT(*) FROM groups"
        ).fetchone()[0]

        messages = db.execute(
            "SELECT COALESCE(SUM(message_count), 0) FROM users"
        ).fetchone()[0]

    return {
        "keywords": keywords,
        "replies": replies,
        "users": users,
        "groups": groups,
        "messages": messages,
    }


def backup_database():
    backup_path = DB_PATH.parent / "memory_backup.db"

    with connect() as source:
        with sqlite3.connect(backup_path) as destination:
            source.backup(destination)

    return backup_path


def init_friend_settings():
    with connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO settings(name, value) VALUES(?, ?)",
            ("anti_ads", "1")
        )
        db.execute(
            "INSERT OR IGNORE INTO settings(name, value) VALUES(?, ?)",
            ("goodbye", "1")
        )


# ---------------- MEDIA REPLY SYSTEM ----------------


def ensure_media_reply_table():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS media_replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL,
                source_chat_id INTEGER,
                source_message_id INTEGER,
                file_id TEXT,
                file_type TEXT,
                caption TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(media_replies)")
        }
        additions = {
            "file_id": "TEXT",
            "file_type": "TEXT",
            "caption": "TEXT",
            "caption_entities": "TEXT",
            "local_path": "TEXT",
        "buttons_json": "TEXT",
        }
        for name, sql_type in additions.items():
            if name not in columns:
                db.execute(
                    f"ALTER TABLE media_replies ADD COLUMN {name} {sql_type}"
                )
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_media_replies_keyword
            ON media_replies(keyword)
        """)


def add_media_reply(
    keyword,
    file_type=None,
    caption=None,
    local_path=None,
    caption_entities=None,
    source_chat_id=None,
    source_message_id=None,
    file_id=None,
    buttons=None,
    return_id=False,
):
    keyword = normalize(keyword)

    if (
        not keyword
        or not file_type
        or (not local_path and not file_id)
        or source_chat_id is None
        or source_message_id is None
    ):
        return False

    ensure_media_reply_table()

    try:
        with connect() as db:
            cursor = db.execute("""
                INSERT INTO media_replies(
                    keyword,
                    source_chat_id,
                    source_message_id,
                    file_type,
                    caption,
                    caption_entities,
                    local_path,
                    file_id,
                    buttons_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                keyword,
                source_chat_id,
                source_message_id,
                file_type,
                caption,
                json.dumps(
                    caption_entities or [],
                    ensure_ascii=False
                ),
                local_path,
                file_id,
                json.dumps(buttons or [], ensure_ascii=False),
            ))

        invalidate_keyword_cache()
        return cursor.lastrowid if return_id else True

    except sqlite3.Error as exc:
        print(f"add_media_reply database error: {exc}")
        return False


def get_media_replies(keyword):
    ensure_media_reply_table()
    with connect() as db:
        return db.execute("""
            SELECT *
            FROM media_replies
            WHERE keyword = ?
            ORDER BY id
        """, (normalize(keyword),)).fetchall()


def find_matching_keywords(message):
    message = normalize(message)
    if not message:
        return []

    ensure_media_reply_table()

    with connect() as db:
        rows = db.execute("""
            SELECT keyword FROM memories
            UNION
            SELECT keyword FROM media_replies
        """).fetchall()

    keywords = {
        normalize(row["keyword"])
        for row in rows
        if row["keyword"]
    }

    def matches(keyword):
        if not keyword:
            return False

        # English keywords: exact substring
        if keyword.isascii():
            return keyword in message

        # Myanmar keywords: characters must appear in order.
        pos = 0
        for char in keyword:
            pos = message.find(char, pos)
            if pos < 0:
                return False
            pos += 1
        return True

    return sorted(
        (k for k in keywords if matches(k)),
        key=len,
        reverse=True,
    )

def delete_keyword(keyword):
    keyword = normalize(keyword)
    ensure_media_reply_table()

    with connect() as db:
        text_count = db.execute(
            "DELETE FROM memories WHERE keyword = ?", (keyword,)
        ).rowcount
        media_count = db.execute(
            "DELETE FROM media_replies WHERE keyword = ?", (keyword,)
        ).rowcount

    invalidate_keyword_cache()
    return text_count + media_count


def list_keywords():
    ensure_media_reply_table()

    with connect() as db:
        return db.execute("""
            SELECT keyword, SUM(reply_count) AS reply_count
            FROM (
                SELECT keyword, COUNT(*) AS reply_count
                FROM memories GROUP BY keyword
                UNION ALL
                SELECT keyword, COUNT(*) AS reply_count
                FROM media_replies GROUP BY keyword
            )
            GROUP BY keyword
            ORDER BY keyword
        """).fetchall()


def get_stats():
    ensure_media_reply_table()

    with connect() as db:
        keywords = db.execute("""
            SELECT COUNT(*) FROM (
                SELECT keyword FROM memories
                UNION
                SELECT keyword FROM media_replies
            )
        """).fetchone()[0]

        text_replies = db.execute(
            "SELECT COUNT(*) FROM memories"
        ).fetchone()[0]

        media_count = db.execute(
            "SELECT COUNT(*) FROM media_replies"
        ).fetchone()[0]

        users = db.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        groups = db.execute(
            "SELECT COUNT(*) FROM groups"
        ).fetchone()[0]

        messages = db.execute(
            "SELECT COALESCE(SUM(message_count), 0) FROM users"
        ).fetchone()[0]

    return {
        "keywords": keywords,
        "replies": text_replies + media_count,
        "users": users,
        "groups": groups,
        "messages": messages,
    }


# ---------------- INDIVIDUAL REPLY DELETE ----------------

def get_reply_items(keyword):
    keyword = normalize(keyword)
    ensure_media_reply_table()

    with connect() as db:
        text_rows = db.execute("""
            SELECT id, keyword, reply
            FROM memories
            WHERE keyword = ?
            ORDER BY id
        """, (keyword,)).fetchall()

        media_rows = db.execute("""
            SELECT id, keyword, source_chat_id, source_message_id,
                   file_id, file_type, caption, local_path
            FROM media_replies
            WHERE keyword = ?
            ORDER BY id
        """, (keyword,)).fetchall()

    items = []

    for row in text_rows:
        items.append({
            "kind": "T",
            "id": row["id"],
            "preview": row["reply"],
        })

    for row in media_rows:
        items.append({
            "kind": "M",
            "id": row["id"],
            "source_chat_id": row["source_chat_id"],
            "source_message_id": row["source_message_id"],
            "file_id": row["file_id"],
            "file_type": row["file_type"],
            "caption": row["caption"],
            "local_path": row["local_path"],
        })

    return items


def get_next_reply_item(keyword):
    """Get next saved reply and persist its rotation."""
    keyword = normalize(keyword)
    if not keyword:
        return None

    ensure_media_reply_table()

    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""
            SELECT
                'text' AS kind,
                m.id,
                m.created_at,
                m.reply,
                (
                    SELECT entities_json
                    FROM memory_entities
                    WHERE memory_id = m.id
                ) AS entities_json,
                NULL AS file_type,
                NULL AS caption,
                NULL AS caption_entities,
                NULL AS local_path,
                NULL AS file_id,
                                    m.buttons_json
            FROM memories AS m
            WHERE m.keyword = ?

            UNION ALL

            SELECT
                'media' AS kind,
                r.id,
                r.created_at,
                NULL AS reply,
                NULL AS entities_json,
                r.file_type,
                r.caption,
                r.caption_entities,
                r.local_path,
                r.file_id,
                                    r.buttons_json
            FROM media_replies AS r
            WHERE r.keyword = ?

            ORDER BY created_at ASC, kind ASC, id ASC
        """, (keyword, keyword)).fetchall()

        if not rows:
            db.execute(
                "DELETE FROM reply_cycles WHERE keyword = ?",
                (keyword,)
            )
            return None

        cycle = db.execute("""
            SELECT next_index
            FROM reply_cycles
            WHERE keyword = ?
        """, (keyword,)).fetchone()

        index = random.randrange(len(rows))
        row = rows[index]
        next_index = (index + 1) % len(rows)

        db.execute("""
            INSERT INTO reply_cycles(keyword, next_index)
            VALUES(?, ?)
            ON CONFLICT(keyword)
            DO UPDATE SET next_index = excluded.next_index
        """, (keyword, next_index))

        if row["kind"] == "text":
            try:
                entities = json.loads(row["entities_json"] or "[]")
            except (TypeError, ValueError):
                entities = []

            try:
                buttons = json.loads(row["buttons_json"] or "[]")
            except (TypeError, ValueError):
                buttons = []

            return {
                "kind": "text",
                "id": row["id"],
                "reply": row["reply"],
                "entities": entities,
                "buttons": buttons,
            }

        try:
            caption_entities = json.loads(
                row["caption_entities"] or "[]"
            )
        except (TypeError, ValueError):
            caption_entities = []

        try:
            buttons = json.loads(row["buttons_json"] or "[]")
        except (TypeError, ValueError):
            buttons = []

        return {
            "kind": "media",
            "id": row["id"],
            "file_type": row["file_type"],
            "caption": row["caption"],
            "caption_entities": caption_entities,
            "local_path": row["local_path"],
            "file_id": row["file_id"],
            "buttons": buttons,
        }




def update_reply_buttons(kind, item_id, buttons):
    if kind == "text":
        table = "memories"
    elif kind == "media":
        table = "media_replies"
    else:
        return False

    try:
        with connect() as db:
            cursor = db.execute(
                f"UPDATE {table} SET buttons_json = ? WHERE id = ?",
                (json.dumps(buttons or [], ensure_ascii=False), int(item_id))
            )
        return cursor.rowcount > 0
    except (sqlite3.Error, TypeError, ValueError) as exc:
        print(f"update_reply_buttons error: {exc}")
        return False


def delete_reply_item(kind, item_id):
    ensure_media_reply_table()

    if kind == "T":
        table = "memories"
    elif kind == "M":
        table = "media_replies"
    else:
        return False

    with connect() as db:
        cursor = db.execute(
            f"DELETE FROM {table} WHERE id = ?",
            (int(item_id),)
        )
        invalidate_keyword_cache()
        return cursor.rowcount > 0

# ===== NICKY GROUP ACTIVITY DATABASE =====

def init_group_activity_tables():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_user_activity (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT DEFAULT '',
                message_count INTEGER DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_member_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                event_date TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_member_events_daily
            ON group_member_events(chat_id, event_date, event)
        """)


def record_group_user_message(chat_id, user):
    if not user or getattr(user, "is_bot", False):
        return
    name = " ".join(
        x for x in [
            getattr(user, "first_name", ""),
            getattr(user, "last_name", "")
        ] if x
    )
    with connect() as db:
        db.execute("""
            INSERT INTO group_user_activity
                (chat_id, user_id, display_name, message_count)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                display_name=excluded.display_name,
                message_count=message_count + 1
        """, (chat_id, user.id, name))


def record_group_member_event(chat_id, user_id, event, event_date):
    if event not in ("join", "leave"):
        return
    with connect() as db:
        db.execute("""
            INSERT INTO group_member_events
                (chat_id, user_id, event, event_date)
            VALUES (?, ?, ?, ?)
        """, (chat_id, user_id, event, event_date))


def get_group_activity_stats(chat_id, event_date):
    with connect() as db:
        totals = db.execute("""
            SELECT
                SUM(CASE WHEN event='join' THEN 1 ELSE 0 END) AS joins,
                SUM(CASE WHEN event='leave' THEN 1 ELSE 0 END) AS leaves
            FROM group_member_events
            WHERE chat_id=? AND event_date=?
        """, (chat_id, event_date)).fetchone()

        top_users = db.execute("""
            SELECT user_id, display_name, message_count
            FROM group_user_activity
            WHERE chat_id=?
            ORDER BY message_count DESC
            LIMIT 10
        """, (chat_id,)).fetchall()

    return {
        "joins": totals["joins"] or 0,
        "leaves": totals["leaves"] or 0,
        "top_users": top_users,
    }



# ===== NICKY DAILY MESSAGE TYPE STATISTICS =====

def init_group_message_stats():
    columns = """
        total_messages INTEGER DEFAULT 0,
        text_messages INTEGER DEFAULT 0,
        photos INTEGER DEFAULT 0,
        videos INTEGER DEFAULT 0,
        audios INTEGER DEFAULT 0,
        voice INTEGER DEFAULT 0,
        documents INTEGER DEFAULT 0,
        stickers INTEGER DEFAULT 0,
        gifs INTEGER DEFAULT 0,
        video_notes INTEGER DEFAULT 0,
        photo_captions INTEGER DEFAULT 0,
        video_captions INTEGER DEFAULT 0,
        captions INTEGER DEFAULT 0,
        emoji_messages INTEGER DEFAULT 0,
        other_messages INTEGER DEFAULT 0
    """

    with connect() as db:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS group_message_activity_daily (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT DEFAULT '',
                event_date TEXT NOT NULL,
                {columns},
                PRIMARY KEY (chat_id, user_id, event_date)
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_group_message_daily
            ON group_message_activity_daily(chat_id, event_date)
        """)


def record_group_message_activity(chat_id, user, message, event_date):
    if not user or getattr(user, "is_bot", False):
        return

    name = " ".join(
        x for x in [
            getattr(user, "first_name", ""),
            getattr(user, "last_name", "")
        ] if x
    )

    values = {
        "total_messages": 1,
        "text_messages": 0,
        "photos": 0,
        "videos": 0,
        "audios": 0,
        "voice": 0,
        "documents": 0,
        "stickers": 0,
        "gifs": 0,
        "video_notes": 0,
        "photo_captions": 0,
        "video_captions": 0,
        "captions": 0,
        "emoji_messages": 0,
        "other_messages": 0,
    }

    text = getattr(message, "text", None) or ""
    caption = getattr(message, "caption", None) or ""

    if text:
        values["text_messages"] = 1

    if caption:
        values["captions"] = 1

    if getattr(message, "photo", None):
        values["photos"] = 1
        if caption:
            values["photo_captions"] = 1

    elif getattr(message, "video", None):
        values["videos"] = 1
        if caption:
            values["video_captions"] = 1

    elif getattr(message, "animation", None):
        values["gifs"] = 1

    elif getattr(message, "voice", None):
        values["voice"] = 1

    elif getattr(message, "audio", None):
        values["audios"] = 1

    elif getattr(message, "document", None):
        values["documents"] = 1

    elif getattr(message, "sticker", None):
        values["stickers"] = 1

    elif getattr(message, "video_note", None):
        values["video_notes"] = 1

    elif not text and not caption:
        values["other_messages"] = 1

    # Count messages containing emoji.
    content = text + " " + caption
    if any(
        0x1F000 <= ord(ch) <= 0x1FAFF
        or 0x2600 <= ord(ch) <= 0x27BF
        for ch in content
    ):
        values["emoji_messages"] = 1

    fields = list(values.keys())
    columns = ", ".join(fields)
    placeholders = ", ".join("?" for _ in range(4 + len(fields)))

    updates = ", ".join(
        f"{field}={field}+excluded.{field}"
        for field in fields
    )

    with connect() as db:
        db.execute(
            f"""
            INSERT INTO group_message_activity_daily
            (chat_id, user_id, display_name, event_date, {columns})
            VALUES ({placeholders})
            ON CONFLICT(chat_id, user_id, event_date)
            DO UPDATE SET
                display_name=excluded.display_name,
                {updates}
            """,
            (
                chat_id,
                user.id,
                name,
                event_date,
                *[values[field] for field in fields]
            )
        )


def get_group_daily_message_stats(chat_id, event_date):
    fields = [
        "total_messages", "text_messages", "photos", "videos",
        "audios", "voice", "documents", "stickers", "gifs",
        "video_notes", "photo_captions", "video_captions",
        "captions", "emoji_messages", "other_messages"
    ]

    with connect() as db:
        totals = db.execute(
            f"""
            SELECT {", ".join(
                f"COALESCE(SUM({field}), 0) AS {field}"
                for field in fields
            )}
            FROM group_message_activity_daily
            WHERE chat_id=? AND event_date=?
            """,
            (chat_id, event_date)
        ).fetchone()

        top_users = db.execute("""
            SELECT user_id, display_name, total_messages
            FROM group_message_activity_daily
            WHERE chat_id=? AND event_date=?
            ORDER BY total_messages DESC
            LIMIT 10
        """, (chat_id, event_date)).fetchall()

    result = {field: totals[field] for field in fields}
    result["top_users"] = top_users
    return result


init_group_message_stats()

# ===== END NICKY DAILY MESSAGE TYPE STATISTICS =====


# ===== END NICKY GROUP ACTIVITY DATABASE =====

# Initialize activity tables on startup
init_group_activity_tables()
