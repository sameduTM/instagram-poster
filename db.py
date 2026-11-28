"""
Tiny SQLite data layer. No ORM — just plain SQL, kept simple on purpose.

Two tables:
  accounts        -> one row per connected or previously connected Instagram account
  scheduled_posts -> every post you've asked the app to publish, plus its status
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from config import Config

DB_PATH = Config.DATABASE_PATH


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_connection()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ig_user_id TEXT UNIQUE NOT NULL,
            username TEXT,
            access_token TEXT NOT NULL,
            token_expires_at TEXT NOT NULL,
            is_connected INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS scheduled_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            caption TEXT,
            media_url TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'IMAGE',   -- IMAGE | VIDEO | REELS
            scheduled_time TEXT NOT NULL,                -- ISO 8601, UTC
            recurrence_type TEXT NOT NULL DEFAULT 'once', -- once|daily_30|daily_forever|weekend_forever
            status TEXT NOT NULL DEFAULT 'pending',      -- pending|processing|published|failed|canceled
            published_at TEXT,
            container_id TEXT,
            ig_media_id TEXT,
            permalink TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS app_settings (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS post_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            caption TEXT NOT NULL DEFAULT '',
            media_url TEXT NOT NULL DEFAULT '',
            media_type TEXT NOT NULL DEFAULT 'IMAGE',
            scheduled_time TEXT NOT NULL DEFAULT '',
            recurrence_type TEXT NOT NULL DEFAULT 'once',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS caption_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            name TEXT NOT NULL,
            caption TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'IMAGE',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(account_id, name)
        );
        """
    )

    columns = [row[1] for row in conn.execute("PRAGMA table_info(scheduled_posts)")]
    if "recurrence_type" not in columns:
        conn.execute("ALTER TABLE scheduled_posts ADD COLUMN recurrence_type TEXT NOT NULL DEFAULT 'once'")
    if "published_at" not in columns:
        conn.execute("ALTER TABLE scheduled_posts ADD COLUMN published_at TEXT")
    account_columns = [row[1] for row in conn.execute("PRAGMA table_info(accounts)")]
    if "is_connected" not in account_columns:
        conn.execute("ALTER TABLE accounts ADD COLUMN is_connected INTEGER NOT NULL DEFAULT 1")
    conn.execute(
        """UPDATE scheduled_posts SET published_at=updated_at
           WHERE status='published' AND published_at IS NULL"""
    )

    conn.execute(
        "INSERT OR IGNORE INTO app_settings (name, value) VALUES ('auto_delete_failed_posts', 'true')"
    )
    auto_delete = conn.execute(
        "SELECT value FROM app_settings WHERE name='auto_delete_failed_posts'"
    ).fetchone()
    if auto_delete and auto_delete["value"] == "true":
        conn.execute("DELETE FROM scheduled_posts WHERE status='failed'")

    conn.commit()
    conn.close()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def next_weekend_start(start_dt):
    """Return start_dt if it is Fri-Sun, otherwise the next Friday."""
    start_dt = start_dt.astimezone(timezone.utc)
    if start_dt.weekday() >= 4:
        return start_dt
    days_until_friday = (4 - start_dt.weekday()) % 7
    return start_dt + timedelta(days=days_until_friday)


# ---------------------------------------------------------------- accounts --

def save_account(ig_user_id, username, access_token, token_expires_at):
    conn = get_connection()
    existing = conn.execute(
        "SELECT id FROM accounts WHERE ig_user_id = ?", (ig_user_id,)
    ).fetchone()
    ts = now_iso()
    if existing:
        conn.execute(
            """UPDATE accounts SET username=?, access_token=?, token_expires_at=?,
               is_connected=1, updated_at=?
               WHERE ig_user_id=?""",
            (username, access_token, token_expires_at, ts, ig_user_id),
        )
        account_id = existing["id"]
    else:
        cur = conn.execute(
            """INSERT INTO accounts (ig_user_id, username, access_token, token_expires_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (ig_user_id, username, access_token, token_expires_at, ts, ts),
        )
        account_id = cur.lastrowid
    conn.commit()
    conn.close()
    return account_id


def get_active_account():
    """Return the explicitly selected account, or most recently updated account."""
    conn = get_connection()
    active_id = conn.execute(
        "SELECT value FROM app_settings WHERE name='active_instagram_account_id'"
    ).fetchone()
    row = None
    if active_id:
        try:
            row = conn.execute(
                "SELECT * FROM accounts WHERE id=? AND is_connected=1",
                (int(active_id["value"]),),
            ).fetchone()
        except (TypeError, ValueError):
            row = None
    if not row:
        row = conn.execute(
            "SELECT * FROM accounts WHERE is_connected=1 ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_active_account(account_id):
    conn = get_connection()
    exists = conn.execute(
        "SELECT 1 FROM accounts WHERE id=? AND is_connected=1", (account_id,)
    ).fetchone()
    if not exists:
        conn.close()
        return False
    conn.execute(
        """INSERT INTO app_settings (name, value) VALUES ('active_instagram_account_id', ?)
           ON CONFLICT(name) DO UPDATE SET value=excluded.value""",
        (str(account_id),),
    )
    conn.commit()
    conn.close()
    return True


def get_all_accounts():
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM accounts WHERE is_connected=1 ORDER BY updated_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def save_post_draft(account_id, caption, media_url, media_type, scheduled_time, recurrence_type):
    conn = get_connection()
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO post_drafts
           (account_id, caption, media_url, media_type, scheduled_time, recurrence_type,
            created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (account_id, caption, media_url, media_type, scheduled_time, recurrence_type, ts, ts),
    )
    conn.commit()
    draft_id = cur.lastrowid
    conn.close()
    return draft_id


def update_post_draft(draft_id, account_id, caption, media_url, media_type, scheduled_time, recurrence_type):
    conn = get_connection()
    cursor = conn.execute(
        """UPDATE post_drafts
           SET caption=?, media_url=?, media_type=?, scheduled_time=?,
               recurrence_type=?, updated_at=?
           WHERE id=? AND account_id=?""",
        (
            caption,
            media_url,
            media_type,
            scheduled_time,
            recurrence_type,
            now_iso(),
            draft_id,
            account_id,
        ),
    )
    conn.commit()
    updated = cursor.rowcount == 1
    conn.close()
    return updated


def get_post_draft(draft_id, account_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM post_drafts WHERE id=? AND account_id=?",
        (draft_id, account_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_post_drafts(account_id):
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM post_drafts WHERE account_id=? ORDER BY updated_at DESC",
        (account_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def delete_post_draft(draft_id, account_id):
    conn = get_connection()
    cursor = conn.execute(
        "DELETE FROM post_drafts WHERE id=? AND account_id=?",
        (draft_id, account_id),
    )
    conn.commit()
    deleted = cursor.rowcount == 1
    conn.close()
    return deleted


def save_caption_template(account_id, name, caption, media_type):
    conn = get_connection()
    ts = now_iso()
    try:
        cur = conn.execute(
            """INSERT INTO caption_templates
               (account_id, name, caption, media_type, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (account_id, name, caption, media_type, ts, ts),
        )
    except sqlite3.IntegrityError as error:
        conn.close()
        if "UNIQUE constraint failed" in str(error):
            return None
        raise
    conn.commit()
    template_id = cur.lastrowid
    conn.close()
    return template_id


def get_caption_template(template_id, account_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM caption_templates WHERE id=? AND account_id=?",
        (template_id, account_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_caption_templates(account_id):
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM caption_templates WHERE account_id=? ORDER BY name COLLATE NOCASE",
        (account_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def delete_caption_template(template_id, account_id):
    conn = get_connection()
    cursor = conn.execute(
        "DELETE FROM caption_templates WHERE id=? AND account_id=?",
        (template_id, account_id),
    )
    conn.commit()
    deleted = cursor.rowcount == 1
    conn.close()
    return deleted


def disconnect_account(account_id):
    """Disconnect locally without deleting history; queued posts must be cleared first."""
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    account = conn.execute(
        "SELECT id, is_connected FROM accounts WHERE id=?", (account_id,)
    ).fetchone()
    if not account or not account["is_connected"]:
        conn.rollback()
        conn.close()
        return "missing", 0

    pending_count = conn.execute(
        """SELECT COUNT(*) FROM scheduled_posts
           WHERE account_id=? AND status IN ('pending', 'processing')""",
        (account_id,),
    ).fetchone()[0]
    if pending_count:
        conn.rollback()
        conn.close()
        return "pending_posts", pending_count

    conn.execute(
        "UPDATE accounts SET access_token='', is_connected=0, updated_at=? WHERE id=?",
        (now_iso(), account_id),
    )
    active_id = conn.execute(
        "SELECT value FROM app_settings WHERE name='active_instagram_account_id'"
    ).fetchone()
    if active_id and active_id["value"] == str(account_id):
        next_account = conn.execute(
            """SELECT id FROM accounts WHERE is_connected=1
               ORDER BY updated_at DESC LIMIT 1"""
        ).fetchone()
        if next_account:
            conn.execute(
                "UPDATE app_settings SET value=? WHERE name='active_instagram_account_id'",
                (str(next_account["id"]),),
            )
        else:
            conn.execute(
                "DELETE FROM app_settings WHERE name='active_instagram_account_id'"
            )
    conn.commit()
    conn.close()
    return "disconnected", 0


def update_account_token(account_id, access_token, token_expires_at):
    conn = get_connection()
    conn.execute(
        "UPDATE accounts SET access_token=?, token_expires_at=?, updated_at=? WHERE id=?",
        (access_token, token_expires_at, now_iso(), account_id),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------- scheduled posts --

def create_scheduled_post(
    account_id,
    caption,
    media_url,
    media_type,
    scheduled_time,
    recurrence_type="once",
):
    conn = get_connection()
    ts = now_iso()
    cur = conn.execute(
        """INSERT INTO scheduled_posts
           (account_id, caption, media_url, media_type, scheduled_time, recurrence_type, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
        (account_id, caption, media_url, media_type, scheduled_time, recurrence_type, ts, ts),
    )
    conn.commit()
    new_id = cur.lastrowid
    conn.close()
    return new_id


def create_daily_series(account_id, caption, media_url, media_type, scheduled_time, recurrence_type="daily_30"):
    """Creates a series of daily posts for a first-time schedule."""
    if recurrence_type not in ("daily_30", "daily_forever"):
        raise ValueError("Unsupported recurrence_type")

    posted_ids = []
    if recurrence_type == "daily_30":
        try:
            start_dt = datetime.fromisoformat(scheduled_time)
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=timezone.utc)
            else:
                start_dt = start_dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            start_dt = datetime.now(timezone.utc)

        for i in range(30):
            run_dt = start_dt + timedelta(days=i)
            post_id = create_scheduled_post(
                account_id=account_id,
                caption=caption,
                media_url=media_url,
                media_type=media_type,
                scheduled_time=run_dt.isoformat(),
                recurrence_type="daily_30",
            )
            posted_ids.append(post_id)
        return posted_ids

    # daily_forever is a single seed row that self-repeats in scheduler.
    post_id = create_scheduled_post(
        account_id=account_id,
        caption=caption,
        media_url=media_url,
        media_type=media_type,
        scheduled_time=scheduled_time,
        recurrence_type="daily_forever",
    )
    return [post_id]


def get_post(post_id):
    conn = get_connection()
    row = conn.execute("SELECT * FROM scheduled_posts WHERE id=?", (post_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_posts():
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM scheduled_posts ORDER BY scheduled_time DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_setting(name, default=None):
    conn = get_connection()
    row = conn.execute("SELECT value FROM app_settings WHERE name=?", (name,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(name, value):
    conn = get_connection()
    conn.execute(
        """INSERT INTO app_settings (name, value) VALUES (?, ?)
           ON CONFLICT(name) DO UPDATE SET value=excluded.value""",
        (name, str(value)),
    )
    conn.commit()
    conn.close()


def get_post_status_counts(account_id=None):
    counts = {status: 0 for status in ("pending", "processing", "published", "failed", "canceled")}
    conn = get_connection()
    if account_id is None:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM scheduled_posts GROUP BY status"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM scheduled_posts WHERE account_id=? GROUP BY status",
            (account_id,),
        ).fetchall()
    conn.close()
    counts.update({row["status"]: row["count"] for row in rows if row["status"] in counts})
    return counts


def get_publishing_analytics(account_id=None):
    """Return local publishing history, not Instagram reach or engagement metrics."""
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (account_id,) if account_id is not None else ()
    published_total = conn.execute(
        f"SELECT COUNT(*) FROM scheduled_posts WHERE status='published'{account_filter}",
        params,
    ).fetchone()[0]
    published_last_30_days = conn.execute(
        f"""SELECT COUNT(*) FROM scheduled_posts
            WHERE status='published' AND published_at IS NOT NULL
              AND julianday(published_at) >= julianday('now', '-30 days'){account_filter}""",
        params,
    ).fetchone()[0]
    history = conn.execute(
        f"""SELECT published_at FROM scheduled_posts
            WHERE status='published' AND published_at IS NOT NULL
              AND julianday(published_at) >= julianday('now', '-90 days'){account_filter}
            ORDER BY julianday(published_at) DESC LIMIT 500""",
        params,
    ).fetchall()
    conn.close()
    return {
        "published_total": published_total,
        "published_last_30_days": published_last_30_days,
        "published_history": [row["published_at"] for row in history],
    }


def get_posts_page(page=1, per_page=10, status=None, account_id=None):
    """Return one page of posts and the total number of posts."""
    page = max(1, int(page))
    per_page = min(100, max(1, int(per_page)))
    offset = (page - 1) * per_page

    conn = get_connection()
    clauses = []
    params = []
    if status in ("pending", "processing", "published", "failed", "canceled"):
        clauses.append("status=?")
        params.append(status)
    if account_id is not None:
        clauses.append("account_id=?")
        params.append(account_id)
    where_clause = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    if where_clause:
        rows = conn.execute(
            f"""SELECT * FROM scheduled_posts{where_clause}
               ORDER BY scheduled_time DESC LIMIT ? OFFSET ?""",
            (*params, per_page, offset),
        ).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) FROM scheduled_posts{where_clause}", params
        ).fetchone()[0]
    else:
        rows = conn.execute(
            """SELECT * FROM scheduled_posts
               ORDER BY scheduled_time DESC
               LIMIT ? OFFSET ?""",
            (per_page, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM scheduled_posts").fetchone()[0]
    conn.close()
    return [dict(row) for row in rows], total


def get_upcoming_posts(limit=4, account_id=None):
    """Return the next pending posts in chronological order."""
    limit = min(20, max(1, int(limit)))
    conn = get_connection()
    if account_id is None:
        rows = conn.execute(
            """SELECT * FROM scheduled_posts
               WHERE status='pending' ORDER BY scheduled_time ASC LIMIT ?""",
            (limit,),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM scheduled_posts
               WHERE status='pending' AND account_id=?
               ORDER BY scheduled_time ASC LIMIT ?""",
            (account_id, limit),
        ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_calendar_posts(start_time, end_time, account_id=None):
    """Return scheduled post fields within a calendar range."""
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (start_time, end_time, account_id) if account_id is not None else (start_time, end_time)
    rows = conn.execute(
        f"""SELECT id, caption, media_url, media_type, scheduled_time, status, recurrence_type
            FROM scheduled_posts
            WHERE julianday(scheduled_time) >= julianday(?)
              AND julianday(scheduled_time) < julianday(?) {account_filter}
            ORDER BY julianday(scheduled_time) ASC""",
        params,
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def update_pending_post(post_id, caption, media_url, media_type, scheduled_time, account_id=None):
    """Update an unprocessed post without changing its recurrence behavior."""
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (caption, media_url, media_type, scheduled_time, now_iso(), post_id)
    if account_id is not None:
        params += (account_id,)
    cursor = conn.execute(
        f"""UPDATE scheduled_posts
            SET caption=?, media_url=?, media_type=?, scheduled_time=?, updated_at=?
            WHERE id=? AND status='pending'{account_filter}""",
        params,
    )
    updated = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return updated


def delete_failed_posts(account_id=None):
    conn = get_connection()
    if account_id is None:
        cursor = conn.execute("DELETE FROM scheduled_posts WHERE status='failed'")
    else:
        cursor = conn.execute(
            "DELETE FROM scheduled_posts WHERE status='failed' AND account_id=?",
            (account_id,),
        )
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted


def delete_failed_post(post_id, account_id=None):
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (post_id, account_id) if account_id is not None else (post_id,)
    cursor = conn.execute(
        f"DELETE FROM scheduled_posts WHERE id=? AND status='failed'{account_filter}",
        params,
    )
    deleted = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return deleted


def delete_posts(post_ids, account_id=None):
    """Delete selected posts only when they are pending or failed."""
    ids = list(dict.fromkeys(post_ids))
    if not ids:
        return 0

    placeholders = ",".join("?" for _ in ids)
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (*ids, account_id) if account_id is not None else ids
    cursor = conn.execute(
        f"""DELETE FROM scheduled_posts
            WHERE id IN ({placeholders}) AND status IN ('pending', 'failed'){account_filter}""",
        params,
    )
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted


def get_due_posts(now_iso_str):
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM scheduled_posts WHERE status='pending' AND scheduled_time <= ?",
        (now_iso_str,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_post_status(post_id, status, **fields):
    """fields can include: container_id, ig_media_id, permalink, error_message"""
    if status == "failed" and get_setting("auto_delete_failed_posts", "true") == "true":
        conn = get_connection()
        conn.execute("DELETE FROM scheduled_posts WHERE id=?", (post_id,))
        conn.commit()
        conn.close()
        return False

    allowed = {"container_id", "ig_media_id", "permalink", "error_message"}
    set_clauses = ["status=?", "updated_at=?"]
    values = [status, now_iso()]
    if status == "published":
        set_clauses.append("published_at=?")
        values.append(values[1])
    for key, value in fields.items():
        if key in allowed:
            set_clauses.append(f"{key}=?")
            values.append(value)
    values.append(post_id)
    conn = get_connection()
    conn.execute(
        f"UPDATE scheduled_posts SET {', '.join(set_clauses)} WHERE id=?", values
    )
    conn.commit()
    updated = conn.total_changes > 0
    conn.close()
    return updated


def cancel_post(post_id, account_id=None):
    conn = get_connection()
    account_filter = " AND account_id=?" if account_id is not None else ""
    params = (now_iso(), post_id, account_id) if account_id is not None else (now_iso(), post_id)
    conn.execute(
        f"""UPDATE scheduled_posts SET status='canceled', updated_at=?
            WHERE id=? AND status='pending'{account_filter}""",
        params,
    )
    conn.commit()
    conn.close()
