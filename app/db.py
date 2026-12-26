from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    handle TEXT NOT NULL COLLATE NOCASE UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    group_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    archived_at TEXT
);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    origin_url TEXT,
    platform_id TEXT,
    uploader TEXT,
    account_id TEXT,
    category_id TEXT,
    local_name TEXT,
    path TEXT NOT NULL DEFAULT '',
    thumb_path TEXT,
    duration REAL NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    fps REAL,
    has_audio INTEGER NOT NULL DEFAULT 0,
    filesize INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'importing',
    error TEXT,
    rights_confirmed_at TEXT,
    created_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_sources_created ON sources(created_at DESC);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    error TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    result TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    account_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    preset TEXT NOT NULL,
    target_duration REAL NOT NULL,
    count INTEGER NOT NULL,
    seed INTEGER NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_batches_created ON batches(created_at DESC);

CREATE TABLE IF NOT EXISTS variants (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    cover_path TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    error TEXT,
    duration REAL NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    fps REAL,
    filesize INTEGER NOT NULL DEFAULT 0,
    seed INTEGER NOT NULL DEFAULT 0,
    plan_json TEXT NOT NULL DEFAULT '{}',
    metrics_json TEXT NOT NULL DEFAULT '{}',
    render_seconds REAL,
    encoder TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(batch_id) REFERENCES batches(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_variants_batch ON variants(batch_id);
CREATE INDEX IF NOT EXISTS idx_variants_created ON variants(created_at DESC);

CREATE TABLE IF NOT EXISTS variant_exports (
    variant_id TEXT PRIMARY KEY,
    export_dir TEXT NOT NULL,
    style_folder TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    filesize INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    exported_at TEXT NOT NULL,
    FOREIGN KEY(variant_id) REFERENCES variants(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audio_tracks (
    id TEXT PRIMARY KEY,
    file TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    duration REAL NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    sha1 TEXT,
    source TEXT NOT NULL DEFAULT 'upload',
    license TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audio_created ON audio_tracks(created_at ASC);

CREATE TABLE IF NOT EXISTS categories (
    id TEXT PRIMARY KEY,
    account_id TEXT,
    name TEXT NOT NULL COLLATE NOCASE,
    color TEXT NOT NULL DEFAULT '#c8ff4d',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discoveries (
    id TEXT PRIMARY KEY,
    account_id TEXT,
    input_kind TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    handle TEXT,
    title TEXT NOT NULL DEFAULT '',
    entries_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_discoveries_created ON discoveries(created_at DESC);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._init_lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _initialize(self) -> None:
        with self._init_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = self._connect()
            try:
                conn.executescript(SCHEMA)
                self._migrate(conn)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Bring databases created by earlier MashCut versions up to date.

        The first version stored exactly one handle in ``settings.handle``.
        Promote it to a real account once, then link the URL sources that were
        imported for it. Content created before per-account isolation is
        claimed by the account that was active at upgrade time.
        """
        if "account_id" not in self._columns(conn, "sources"):
            conn.execute("ALTER TABLE sources ADD COLUMN account_id TEXT")
        if "category_id" not in self._columns(conn, "sources"):
            conn.execute("ALTER TABLE sources ADD COLUMN category_id TEXT")
        if "account_id" not in self._columns(conn, "batches"):
            conn.execute("ALTER TABLE batches ADD COLUMN account_id TEXT")
        if "account_id" not in self._columns(conn, "categories"):
            conn.execute("ALTER TABLE categories ADD COLUMN account_id TEXT")
        if "account_id" not in self._columns(conn, "discoveries"):
            conn.execute("ALTER TABLE discoveries ADD COLUMN account_id TEXT")
        if "archived_at" not in self._columns(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN archived_at TEXT")
        if "group_name" not in self._columns(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sources_account ON sources(account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sources_category ON sources(category_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_batches_account ON batches(account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_categories_account ON categories(account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_discoveries_account ON discoveries(account_id)")

        # Categories used to have a global UNIQUE(name) constraint. Rebuild that
        # table once so the same category name can exist in different accounts.
        global_name_unique = False
        for index in conn.execute("PRAGMA index_list(categories)").fetchall():
            if not int(index[2]):
                continue
            cols = [row[2] for row in conn.execute(f'PRAGMA index_info("{index[1]}")').fetchall()]
            if cols == ["name"]:
                global_name_unique = True
                break
        if global_name_unique:
            conn.execute(
                "CREATE TABLE categories_scoped ("
                "id TEXT PRIMARY KEY, account_id TEXT, name TEXT NOT NULL COLLATE NOCASE, "
                "color TEXT NOT NULL DEFAULT '#c8ff4d', created_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO categories_scoped(id, account_id, name, color, created_at) "
                "SELECT id, account_id, name, color, created_at FROM categories"
            )
            conn.execute("DROP TABLE categories")
            conn.execute("ALTER TABLE categories_scoped RENAME TO categories")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_categories_account ON categories(account_id)")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_categories_account_name "
            "ON categories(account_id, name COLLATE NOCASE)"
        )

        legacy = conn.execute("SELECT value FROM settings WHERE key = 'handle'").fetchone()
        legacy_handle = str(legacy[0]).strip().lstrip("@").strip() if legacy else ""
        account = None
        if legacy_handle:
            account = conn.execute(
                "SELECT id FROM accounts WHERE handle = ? COLLATE NOCASE",
                (legacy_handle,),
            ).fetchone()
            if account is None:
                count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
                if count == 0:
                    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    account_id = f"acc_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO accounts(id, handle, name, created_at, last_used_at) VALUES(?,?,?,?,?)",
                        (account_id, legacy_handle, "", now, now),
                    )
                    account = (account_id,)
        active = conn.execute(
            "SELECT value FROM settings WHERE key = 'active_account_id'"
        ).fetchone()
        active_id = str(active[0]) if active else ""
        if active_id and not conn.execute(
            "SELECT 1 FROM accounts WHERE id = ? AND archived_at IS NULL", (active_id,)
        ).fetchone():
            active_id = ""
        if not active_id and account:
            active_id = str(account[0])
        if active_id and (not active or active_id != str(active[0])):
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('active_account_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (active_id,),
            )
        # One-time upgrade from the shared workspace to per-account isolation.
        scope_version = conn.execute(
            "SELECT value FROM settings WHERE key = 'content_scope_version'"
        ).fetchone()
        if active_id and not scope_version:
            # Sources already carry the submitting account when they were
            # imported with multi-account support; local/demo/legacy rows are
            # claimed by the account that was active during the upgrade.
            conn.execute("UPDATE sources SET account_id = ? WHERE account_id IS NULL", (active_id,))
            # Outputs can be attributed more precisely from the sources they
            # used, which matters when several accounts existed before the
            # isolation upgrade.
            for batch in conn.execute(
                "SELECT id, settings_json FROM batches WHERE account_id IS NULL"
            ).fetchall():
                inferred = active_id
                try:
                    settings = json.loads(batch[1] or "{}")
                except (TypeError, ValueError):
                    settings = {}
                source_ids = settings.get("source_ids") if isinstance(settings, dict) else None
                if isinstance(source_ids, list) and source_ids:
                    marks = ",".join("?" for _ in source_ids)
                    owners = conn.execute(
                        f"SELECT DISTINCT account_id FROM sources WHERE id IN ({marks}) AND account_id IS NOT NULL",
                        tuple(str(item) for item in source_ids),
                    ).fetchall()
                    if len(owners) == 1:
                        inferred = str(owners[0][0])
                conn.execute("UPDATE batches SET account_id = ? WHERE id = ?", (inferred, batch[0]))
            # A category used by exactly one account follows that account;
            # otherwise it goes to the currently active account.
            for category in conn.execute(
                "SELECT id FROM categories WHERE account_id IS NULL"
            ).fetchall():
                owners = conn.execute(
                    "SELECT DISTINCT account_id FROM sources "
                    "WHERE category_id = ? AND account_id IS NOT NULL",
                    (category[0],),
                ).fetchall()
                inferred = str(owners[0][0]) if len(owners) == 1 else active_id
                conn.execute("UPDATE categories SET account_id = ? WHERE id = ?", (inferred, category[0]))
            # A shared legacy category can only belong to one account. Sources
            # in other accounts must not keep a dangling cross-account category.
            conn.execute(
                "UPDATE sources SET category_id = NULL "
                "WHERE category_id IS NOT NULL AND EXISTS ("
                " SELECT 1 FROM categories c WHERE c.id = sources.category_id "
                " AND c.account_id IS NOT NULL AND c.account_id IS NOT sources.account_id)"
            )
            # Discoveries name the account handle they were read for.
            for discovery in conn.execute(
                "SELECT id, handle FROM discoveries WHERE account_id IS NULL"
            ).fetchall():
                owner = conn.execute(
                    "SELECT id FROM accounts WHERE handle = ? COLLATE NOCASE AND archived_at IS NULL",
                    (discovery[1] or "",),
                ).fetchone()
                inferred = str(owner[0]) if owner else active_id
                conn.execute("UPDATE discoveries SET account_id = ? WHERE id = ?", (inferred, discovery[0]))
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('content_scope_version', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
        # Earlier versions did not record which account a URL belonged to. The
        # uploader field was initialised from the bound handle, so matching rows
        # can be attached safely without changing their author validation.
        if account and legacy_handle:
            conn.execute(
                "UPDATE categories SET account_id = ? "
                "WHERE account_id IS NULL AND id IN ("
                " SELECT category_id FROM sources WHERE account_id IS NULL "
                " AND kind = 'url' AND lower(uploader) = lower(?) AND category_id IS NOT NULL)",
                (account[0], legacy_handle),
            )
            conn.execute(
                "UPDATE sources SET account_id = ? "
                "WHERE account_id IS NULL AND kind = 'url' AND lower(uploader) = lower(?)",
                (account[0], legacy_handle),
            )
        # A category belongs to exactly one account. Clear stale links left by
        # older builds, then let the database reject any future cross-account
        # assignment even if a new code path forgets to validate it.
        conn.execute(
            "UPDATE sources SET category_id = NULL "
            "WHERE category_id IS NOT NULL AND NOT EXISTS ("
            " SELECT 1 FROM categories c WHERE c.id = sources.category_id "
            " AND c.account_id IS sources.account_id)"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_sources_category_insert "
            "BEFORE INSERT ON sources FOR EACH ROW "
            "WHEN NEW.category_id IS NOT NULL AND NOT EXISTS ("
            " SELECT 1 FROM categories c WHERE c.id = NEW.category_id "
            " AND c.account_id IS NEW.account_id)"
            " BEGIN SELECT RAISE(ABORT, 'category belongs to another account'); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_sources_category_update "
            "BEFORE UPDATE OF category_id, account_id ON sources FOR EACH ROW "
            "WHEN NEW.category_id IS NOT NULL AND NOT EXISTS ("
            " SELECT 1 FROM categories c WHERE c.id = NEW.category_id "
            " AND c.account_id IS NEW.account_id)"
            " BEGIN SELECT RAISE(ABORT, 'category belongs to another account'); END"
        )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        conn = self._connect()
        try:
            cursor = conn.execute(sql, tuple(params))
            conn.commit()
            return cursor.rowcount
        finally:
            conn.close()

    def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        conn = self._connect()
        try:
            conn.executemany(sql, [tuple(row) for row in rows])
            conn.commit()
        finally:
            conn.close()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            return [dict(row) for row in conn.execute(sql, tuple(params)).fetchall()]
        finally:
            conn.close()

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(sql, tuple(params)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
