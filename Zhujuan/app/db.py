"""SQLite 访问层：单文件 WAL，轻量 DAO，迁移脚本管版本。"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import DB_PATH, ensure_dirs

_lock = threading.RLock()

SCHEMA_VERSION = 3

MIGRATIONS = [
    """
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS projects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        synopsis TEXT DEFAULT '',
        status TEXT DEFAULT 'draft',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS volumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        "order" INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS chapters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        volume_id INTEGER,
        title TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        "order" INTEGER NOT NULL DEFAULT 0,
        summary TEXT DEFAULT '',
        status TEXT DEFAULT 'draft',
        deleted_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS chapter_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chapter_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        word_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS outline_nodes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        parent_id INTEGER,
        kind TEXT NOT NULL DEFAULT 'node',
        title TEXT NOT NULL,
        content TEXT DEFAULT '',
        "order" INTEGER NOT NULL DEFAULT 0,
        chapter_id INTEGER,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS entities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        kind TEXT NOT NULL DEFAULT 'character',
        name TEXT NOT NULL,
        card_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS relations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        from_id INTEGER NOT NULL,
        to_id INTEGER NOT NULL,
        kind TEXT DEFAULT '关系',
        strength INTEGER DEFAULT 0,
        note TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL,
        day INTEGER,
        title TEXT NOT NULL,
        content TEXT DEFAULT '',
        participants TEXT DEFAULT '',
        chapter_id INTEGER,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_chapters_project ON chapters(project_id, "order");
    CREATE INDEX IF NOT EXISTS idx_versions_chapter ON chapter_versions(chapter_id, id DESC);
    CREATE INDEX IF NOT EXISTS idx_outline_project ON outline_nodes(project_id, "order");
    CREATE INDEX IF NOT EXISTS idx_entities_project ON entities(project_id, kind);
    """,
    """
    CREATE TABLE IF NOT EXISTS quick_runs (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        story TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'planned',
        plan_json TEXT NOT NULL DEFAULT '{}',
        shots_json TEXT NOT NULL DEFAULT '[]',
        video_json TEXT DEFAULT '',
        progress_json TEXT NOT NULL DEFAULT '{}',
        log TEXT NOT NULL DEFAULT '',
        project_id INTEGER,
        error TEXT DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_quick_runs_created ON quick_runs(created_at DESC);
    """,
    """
    ALTER TABLE quick_runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'quick';
    """,
]


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@contextmanager
def connect():
    ensure_dirs()
    with _lock:
        conn = sqlite3.connect(DB_PATH, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        current = int(row["value"]) if row else 0
        for version in range(current, SCHEMA_VERSION):
            conn.executescript(MIGRATIONS[version])
        conn.execute(
            "INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        # FTS5 全文索引（章节）
        conn.executescript(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS chapters_fts USING fts5(
                title, content, content='chapters', content_rowid='id', tokenize='unicode61'
            );
            CREATE TRIGGER IF NOT EXISTS chapters_ai AFTER INSERT ON chapters BEGIN
                INSERT INTO chapters_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
            END;
            CREATE TRIGGER IF NOT EXISTS chapters_ad AFTER DELETE ON chapters BEGIN
                INSERT INTO chapters_fts(chapters_fts, rowid, title, content) VALUES('delete', old.id, old.title, old.content);
            END;
            CREATE TRIGGER IF NOT EXISTS chapters_au AFTER UPDATE ON chapters BEGIN
                INSERT INTO chapters_fts(chapters_fts, rowid, title, content) VALUES('delete', old.id, old.title, old.content);
                INSERT INTO chapters_fts(rowid, title, content) VALUES (new.id, new.title, new.content);
            END;
            """
        )


def rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]


def word_count(text: str) -> int:
    return len("".join(text.split()))


def db_file() -> Path:
    return DB_PATH
