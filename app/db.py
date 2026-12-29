from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .abs_client import AbsIndex, AbsItemSummary

if TYPE_CHECKING:
    from .audible import ProductInfo
    from .config import Settings

VALID_STATES = ("new", "reserved", "bought", "present", "ignored")

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('author', 'series', 'narrator', 'manual')),
    name TEXT NOT NULL,
    asin TEXT,
    region TEXT NOT NULL,
    languages TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_scan_at TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_watches_active ON watches(active);

CREATE TABLE IF NOT EXISTS titles (
    asin TEXT PRIMARY KEY,
    watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    subtitle TEXT,
    authors TEXT NOT NULL DEFAULT '[]',
    series_name TEXT,
    series_asin TEXT,
    sequence TEXT,
    language TEXT,
    release_date TEXT,
    is_preorder INTEGER NOT NULL DEFAULT 0,
    cover_url TEXT,
    narrators TEXT NOT NULL DEFAULT '[]',
    runtime_length_min INTEGER,
    publisher TEXT,
    description TEXT,
    audible_url TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new'
        CHECK (state IN ('new', 'reserved', 'bought', 'present', 'ignored')),
    reserved_by TEXT,
    reserved_at TEXT,
    bought_by TEXT,
    bought_at TEXT,
    ignored_by TEXT,
    ignored_at TEXT,
    abs_item_id TEXT,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    notified_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_titles_state ON titles(state);
CREATE INDEX IF NOT EXISTS idx_titles_watch ON titles(watch_id);

CREATE TABLE IF NOT EXISTS abs_items (
    item_id TEXT PRIMARY KEY,
    asin TEXT,
    norm_title TEXT NOT NULL DEFAULT '',
    norm_authors TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_abs_items_asin ON abs_items(asin);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    language TEXT,
    audiobook_languages TEXT
);
"""

META_DEFAULTS: dict[str, str] = {
    "abs_library_id": "",
    "abs_library_name": "",
    "last_scan_at": "",
    "last_scan_error": "",
    "scan_failures": "0",
    "last_digest_at": "",
    "last_mail_error": "",
    "last_push_at": "",
    "last_push_error": "",
}


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


_TITLE_ADDITIONS: dict[str, str] = {
    "narrators": "TEXT NOT NULL DEFAULT '[]'",
    "runtime_length_min": "INTEGER",
    "publisher": "TEXT",
    "description": "TEXT",
    "released_at": "TEXT",
    "released_notified_at": "TEXT",
}


def _ensure_title_columns(conn: sqlite3.Connection) -> None:
    existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(titles)")}
    for column, ddl in _TITLE_ADDITIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE titles ADD COLUMN {column} {ddl}")


_USER_ADDITIONS: dict[str, str] = {
    "language": "TEXT",
    "audiobook_languages": "TEXT",
}


def _ensure_user_columns(conn: sqlite3.Connection) -> None:
    existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(users)")}
    for column, ddl in _USER_ADDITIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")


_WATCH_TABLE_REBUILD = """
CREATE TABLE watches_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('author', 'series', 'narrator', 'manual')),
    name TEXT NOT NULL,
    asin TEXT,
    region TEXT NOT NULL,
    languages TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_scan_at TEXT,
    last_error TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
)
"""


def _ensure_watch_kinds(conn: sqlite3.Connection) -> None:
    """Rebuild old watches tables whose CHECK constraint lacks narrator/manual."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'watches'"
    ).fetchone()
    if row is None:
        return
    table_sql = str(row["sql"] or "").lower()
    if "narrator" in table_sql and "manual" in table_sql:
        return
    # DROP TABLE would cascade into titles while foreign keys are enabled.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE IF EXISTS watches_new")
        conn.execute(_WATCH_TABLE_REBUILD)
        conn.execute(
            "INSERT INTO watches_new (id, kind, name, asin, region, languages, active,"
            " created_at, last_scan_at, last_error, consecutive_failures)"
            " SELECT id, kind, name, asin, region, languages, active, created_at,"
            " last_scan_at, last_error, consecutive_failures FROM watches"
        )
        conn.execute("DROP TABLE watches")
        conn.execute("ALTER TABLE watches_new RENAME TO watches")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_watches_active ON watches(active)")
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def init_db(path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _ensure_watch_kinds(conn)
        _ensure_title_columns(conn)
        _ensure_user_columns(conn)
    finally:
        conn.close()


@dataclass(frozen=True)
class ReserveResult:
    status: str  # "reserved", "conflict", "missing", or the current state
    reserved_by: str | None = None


def create_watch(
    conn: sqlite3.Connection,
    *,
    kind: str,
    name: str,
    asin: str | None,
    region: str,
    languages: str,
    now: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO watches (kind, name, asin, region, languages, active, created_at)"
        " VALUES (?, ?, ?, ?, ?, 1, ?)",
        (kind, name, asin, region, languages, now),
    )
    if cur.lastrowid is None:
        raise RuntimeError("watch insert returned no row id")
    return int(cur.lastrowid)


def get_watch(conn: sqlite3.Connection, watch_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()


def list_watches(conn: sqlite3.Connection, *, include_manual: bool = False) -> list[sqlite3.Row]:
    if include_manual:
        return list(conn.execute("SELECT * FROM watches ORDER BY id").fetchall())
    return list(conn.execute("SELECT * FROM watches WHERE kind != 'manual' ORDER BY id").fetchall())


def get_or_create_manual_watch(
    conn: sqlite3.Connection, *, region: str, languages: str, now: str
) -> int:
    row = conn.execute(
        "SELECT id FROM watches WHERE kind = 'manual' ORDER BY id LIMIT 1"
    ).fetchone()
    if row is not None:
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO watches (kind, name, asin, region, languages, active, created_at)"
        " VALUES ('manual', 'Manual', NULL, ?, ?, 0, ?)",
        (region, languages, now),
    )
    if cur.lastrowid is None:
        raise RuntimeError("manual watch insert returned no row id")
    return int(cur.lastrowid)


def find_watch(
    conn: sqlite3.Connection, *, kind: str, name: str, asin: str | None = None
) -> sqlite3.Row | None:
    wanted_name = " ".join(name.split()).casefold()
    wanted_asin = (asin or "").strip().upper() or None
    rows = conn.execute("SELECT * FROM watches WHERE kind = ? ORDER BY id", (kind,)).fetchall()
    for row in rows:
        if " ".join(str(row["name"]).split()).casefold() != wanted_name:
            continue
        row_asin = str(row["asin"] or "").strip().upper() or None
        if row_asin == wanted_asin:
            return row
    return None


def set_watch_active(conn: sqlite3.Connection, watch_id: int, active: bool) -> bool:
    cur = conn.execute(
        "UPDATE watches SET active = ? WHERE id = ? AND kind != 'manual'",
        (int(active), watch_id),
    )
    return cur.rowcount == 1


def update_watch(
    conn: sqlite3.Connection,
    watch_id: int,
    *,
    kind: str,
    name: str,
    asin: str | None,
    region: str,
    languages: str,
) -> bool:
    cur = conn.execute(
        "UPDATE watches SET kind = ?, name = ?, asin = ?, region = ?, languages = ?"
        " WHERE id = ? AND kind != 'manual'",
        (kind, name, asin, region, languages, watch_id),
    )
    return cur.rowcount == 1


def delete_watch(conn: sqlite3.Connection, watch_id: int) -> bool:
    cur = conn.execute("DELETE FROM watches WHERE id = ? AND kind != 'manual'", (watch_id,))
    return cur.rowcount == 1


def record_watch_success(conn: sqlite3.Connection, watch_id: int, now: str) -> None:
    conn.execute(
        "UPDATE watches SET last_scan_at = ?, last_error = NULL, consecutive_failures = 0"
        " WHERE id = ?",
        (now, watch_id),
    )


def record_watch_failure(conn: sqlite3.Connection, watch_id: int, error: str) -> int:
    conn.execute(
        "UPDATE watches SET last_error = ?,"
        " consecutive_failures = consecutive_failures + 1 WHERE id = ?",
        (error, watch_id),
    )
    row = conn.execute(
        "SELECT consecutive_failures FROM watches WHERE id = ?", (watch_id,)
    ).fetchone()
    return int(row["consecutive_failures"]) if row is not None else 0


def known_asins(conn: sqlite3.Connection) -> set[str]:
    return {str(row["asin"]) for row in conn.execute("SELECT asin FROM titles").fetchall()}


def insert_title(
    conn: sqlite3.Connection,
    info: ProductInfo,
    *,
    watch_id: int,
    state: str,
    abs_item_id: str | None,
    notified_at: str | None,
    now: str,
) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO titles (asin, watch_id, title, subtitle, authors, series_name,"
        " series_asin, sequence, language, release_date, is_preorder, cover_url, narrators,"
        " runtime_length_min, publisher, description, audible_url, state, abs_item_id,"
        " first_seen_at, updated_at, notified_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            info.asin,
            watch_id,
            info.title,
            info.subtitle,
            json.dumps(list(info.authors)),
            info.series_name,
            info.series_asin,
            info.sequence,
            info.language,
            info.release_date,
            int(info.is_preorder),
            info.cover_url,
            json.dumps(list(info.narrators)),
            info.runtime_length_min,
            info.publisher,
            info.description,
            info.audible_url,
            state,
            abs_item_id,
            now,
            now,
            notified_at,
        ),
    )
    return cur.rowcount == 1


def get_title(conn: sqlite3.Connection, asin: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM titles WHERE asin = ?", (asin,)).fetchone()


def list_titles(conn: sqlite3.Connection, state: str | None = None) -> list[sqlite3.Row]:
    if state is None:
        return list(
            conn.execute(
                "SELECT * FROM titles"
                " ORDER BY COALESCE(release_date, '') DESC, first_seen_at DESC, title"
            ).fetchall()
        )
    return list(
        conn.execute(
            "SELECT * FROM titles WHERE state = ?"
            " ORDER BY COALESCE(release_date, '') DESC, first_seen_at DESC, title",
            (state,),
        ).fetchall()
    )


def title_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts = {state: 0 for state in VALID_STATES}
    for row in conn.execute("SELECT state, COUNT(*) AS n FROM titles GROUP BY state").fetchall():
        state = str(row["state"])
        if state in counts:
            counts[state] = int(row["n"])
    return counts


def titles_to_reconcile(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM titles WHERE state IN ('new', 'reserved', 'bought') ORDER BY asin"
        ).fetchall()
    )


def replace_abs_index(conn: sqlite3.Connection, index: AbsIndex, now: str) -> None:
    """Replace the stored Audiobookshelf library snapshot with ``index``."""
    asin_by_item: dict[str, str] = {}
    for asin, item_id in index.by_asin.items():
        if item_id and asin:
            asin_by_item.setdefault(str(item_id), str(asin).upper())
    rows: dict[str, list[Any]] = {}
    for item_id, asin in asin_by_item.items():
        rows[item_id] = [asin, "", "[]", now]
    for summary in index.items:
        entry = rows.setdefault(summary.item_id, [None, "", "[]", now])
        entry[1] = summary.norm_title
        entry[2] = json.dumps(list(summary.norm_authors))
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM abs_items")
        conn.executemany(
            "INSERT INTO abs_items (item_id, asin, norm_title, norm_authors, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (item_id, values[0], values[1], values[2], values[3])
                for item_id, values in rows.items()
            ],
        )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def load_abs_index(conn: sqlite3.Connection) -> AbsIndex:
    """Load the last stored Audiobookshelf library snapshot."""
    by_asin: dict[str, str] = {}
    summaries: list[AbsItemSummary] = []
    for row in conn.execute(
        "SELECT item_id, asin, norm_title, norm_authors FROM abs_items"
    ).fetchall():
        item_id = str(row["item_id"])
        asin = str(row["asin"] or "").strip().upper()
        if asin:
            by_asin[asin] = item_id
        norm_title = str(row["norm_title"] or "")
        if not norm_title:
            continue
        try:
            authors = json.loads(str(row["norm_authors"] or "[]"))
        except ValueError:
            authors = []
        names = tuple(str(name) for name in (authors if isinstance(authors, list) else []) if name)
        summaries.append(AbsItemSummary(norm_title, names, item_id))
    return AbsIndex(by_asin=by_asin, items=tuple(summaries))


def reserve_title(conn: sqlite3.Connection, asin: str, username: str, now: str) -> ReserveResult:
    cur = conn.execute(
        "UPDATE titles SET state = 'reserved', reserved_by = ?, reserved_at = ?, updated_at = ?"
        " WHERE asin = ? AND state = 'new'",
        (username, now, now, asin),
    )
    if cur.rowcount == 1:
        return ReserveResult("reserved", username)
    row = conn.execute("SELECT state, reserved_by FROM titles WHERE asin = ?", (asin,)).fetchone()
    if row is None:
        return ReserveResult("missing")
    if row["state"] == "reserved":
        return ReserveResult("conflict", row["reserved_by"])
    return ReserveResult(str(row["state"]))


def release_title(conn: sqlite3.Connection, asin: str, username: str, now: str) -> bool:
    cur = conn.execute(
        "UPDATE titles SET state = 'new', reserved_by = NULL, reserved_at = NULL, updated_at = ?"
        " WHERE asin = ? AND state = 'reserved' AND reserved_by = ?",
        (now, asin, username),
    )
    return cur.rowcount == 1


def mark_bought(conn: sqlite3.Connection, asin: str, username: str, now: str) -> bool:
    cur = conn.execute(
        "UPDATE titles SET state = 'bought', bought_by = ?, bought_at = ?, reserved_by = NULL,"
        " reserved_at = NULL, updated_at = ?"
        " WHERE asin = ? AND state = 'reserved' AND reserved_by = ?",
        (username, now, now, asin, username),
    )
    return cur.rowcount == 1


def ignore_title(conn: sqlite3.Connection, asin: str, username: str, now: str) -> bool:
    cur = conn.execute(
        "UPDATE titles SET state = 'ignored', ignored_by = ?, ignored_at = ?, updated_at = ?"
        " WHERE asin = ? AND state = 'new'",
        (username, now, now, asin),
    )
    return cur.rowcount == 1


def mark_present(conn: sqlite3.Connection, asin: str, abs_item_id: str, now: str) -> bool:
    """Mark a title as present in Audiobookshelf.

    Returns True when this call moved an existing title to present. Titles that were
    already present only get their item id refreshed and stay notified.
    """
    row = conn.execute("SELECT state FROM titles WHERE asin = ?", (asin,)).fetchone()
    if row is None:
        return False
    state = str(row["state"])
    if state == "present":
        conn.execute(
            "UPDATE titles SET abs_item_id = ?, updated_at = ?"
            " WHERE asin = ? AND (abs_item_id IS NULL OR abs_item_id != ?)",
            (abs_item_id, now, asin, abs_item_id),
        )
        return False
    if state not in ("new", "reserved", "bought"):
        return False
    conn.execute(
        "UPDATE titles SET state = 'present', abs_item_id = ?, reserved_by = NULL,"
        " reserved_at = NULL, updated_at = ?, notified_at = NULL WHERE asin = ?",
        (abs_item_id, now, asin),
    )
    return True


def pending_new_titles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM titles WHERE state = 'new' AND notified_at IS NULL"
            " ORDER BY release_date, title"
        ).fetchall()
    )


def release_due_preorders(conn: sqlite3.Connection, today: str, now: str) -> int:
    """Clear the preorder flag on titles released on or before ``today``.

    Titles still in the buying flow get a ``released_at`` marker so the next digest
    reports them once as newly available. Returns the number of such titles.
    """
    cur = conn.execute(
        "UPDATE titles SET is_preorder = 0, released_at = ?, updated_at = ?"
        " WHERE is_preorder = 1 AND release_date IS NOT NULL AND release_date != ''"
        " AND substr(release_date, 1, 10) <= ?"
        " AND state IN ('new', 'reserved', 'bought')",
        (now, now, today),
    )
    released = cur.rowcount
    conn.execute(
        "UPDATE titles SET is_preorder = 0, updated_at = ?"
        " WHERE is_preorder = 1 AND release_date IS NOT NULL AND release_date != ''"
        " AND substr(release_date, 1, 10) <= ?",
        (now, today),
    )
    return int(released)


def pending_released_titles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM titles WHERE released_at IS NOT NULL"
            " AND released_notified_at IS NULL"
            " AND state IN ('new', 'reserved', 'bought')"
            " ORDER BY released_at, title"
        ).fetchall()
    )


def mark_released_notified(conn: sqlite3.Connection, now: str) -> None:
    conn.execute(
        "UPDATE titles SET released_notified_at = ?"
        " WHERE released_at IS NOT NULL AND released_notified_at IS NULL"
        " AND state IN ('new', 'reserved', 'bought')",
        (now,),
    )


def pending_arrived_titles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM titles WHERE state = 'present' AND notified_at IS NULL"
            " ORDER BY updated_at, title"
        ).fetchall()
    )


def mark_notified(conn: sqlite3.Connection, now: str) -> None:
    conn.execute(
        "UPDATE titles SET notified_at = ?"
        " WHERE notified_at IS NULL AND state IN ('new', 'present')",
        (now,),
    )


def meta_get(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return META_DEFAULTS.get(key, "")
    return str(row["value"])


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def all_meta(conn: sqlite3.Connection) -> dict[str, Any]:
    meta = dict(META_DEFAULTS)
    for row in conn.execute("SELECT key, value FROM meta").fetchall():
        meta[str(row["key"])] = str(row["value"])
    return meta


def upsert_login(conn: sqlite3.Connection, username: str, now: str, *, admin: bool = False) -> str:
    """Record a login for ``username`` and return the effective role.

    Existing users keep their role. A new user becomes an admin when ``admin`` is set
    (username is listed in ADMIN_USERS) or when this is the very first user.
    """
    count_row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
    is_first = count_row is None or int(count_row["n"]) == 0
    role = "admin" if admin or is_first else "user"
    conn.execute(
        "INSERT OR IGNORE INTO users (username, role, created_at, last_login_at)"
        " VALUES (?, ?, ?, ?)",
        (username, role, now, now),
    )
    conn.execute(
        "UPDATE users SET last_login_at = ? WHERE username = ?",
        (now, username),
    )
    row = conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
    return str(row["role"]) if row is not None else role


def get_user(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM users ORDER BY lower(username), username").fetchall())


def set_user_role(conn: sqlite3.Connection, username: str, role: str) -> bool:
    if role not in ("admin", "user"):
        return False
    cur = conn.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
    return cur.rowcount == 1


def count_admins(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()
    return int(row["n"]) if row is not None else 0


def get_user_preferences(conn: sqlite3.Connection, username: str) -> dict[str, str]:
    """Return the stored UI language and preferred audiobook languages of a user."""
    row = get_user(conn, username)
    if row is None:
        return {"language": "", "audiobook_languages": ""}
    return {
        "language": str(row["language"] or "").strip(),
        "audiobook_languages": str(row["audiobook_languages"] or "").strip(),
    }


def set_user_preferences(
    conn: sqlite3.Connection,
    username: str,
    *,
    language: str,
    audiobook_languages: str,
) -> bool:
    cur = conn.execute(
        "UPDATE users SET language = ?, audiobook_languages = ? WHERE username = ?",
        (language, audiobook_languages, username),
    )
    return cur.rowcount == 1


def effective_settings(conn: sqlite3.Connection, base: Settings) -> Settings:
    """Return ``base`` with stored ``setting.<field>`` meta values applied."""
    try:
        rows = conn.execute("SELECT key, value FROM meta WHERE key LIKE 'setting.%'").fetchall()
    except sqlite3.Error:
        return base
    fields = type(base).model_fields
    updates: dict[str, Any] = {}
    for row in rows:
        key = str(row["key"])[len("setting.") :]
        if key not in fields:
            continue
        raw = str(row["value"])
        annotation = fields[key].annotation
        if annotation is bool:
            lowered = raw.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                updates[key] = True
            elif lowered in {"0", "false", "no", "off"}:
                updates[key] = False
        elif annotation is int:
            try:
                updates[key] = int(raw.strip())
            except ValueError:
                continue
        elif annotation is float:
            try:
                updates[key] = float(raw.strip())
            except ValueError:
                continue
        else:
            updates[key] = raw
    if not updates:
        return base
    return base.model_copy(update=updates)
