"""自动本地备份：SQLite 热备份 + 核心内容 JSON 导出 + SHA-256 清单。"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from .config import BACKUPS, DB_PATH, ensure_dirs, load_settings
from . import db

_lock = threading.Lock()
_last_save = 0.0

CORE_TABLES = [
    "projects", "volumes", "chapters", "chapter_versions", "outline_nodes",
    "entities", "relations", "events",
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_root() -> Path:
    settings = load_settings()
    configured = (settings.get("backup") or {}).get("dir") or ""
    root = Path(configured) if configured else BACKUPS
    root.mkdir(parents=True, exist_ok=True)
    return root


def export_core() -> dict:
    with db.connect() as conn:
        data = {}
        for table in CORE_TABLES:
            try:
                data[table] = db.rows_to_dicts(conn.execute(f'SELECT * FROM "{table}"'))
            except sqlite3.Error:
                data[table] = []
    return {"exported_at": db.now(), "tables": data}


def prune(root: Path) -> list[str]:
    settings = (load_settings().get("backup") or {})
    keep_recent = int(settings.get("keep_recent", 20))
    keep_daily = int(settings.get("keep_daily", 7))
    keep_weekly = int(settings.get("keep_weekly", 4))
    backups = sorted([p for p in root.iterdir() if p.is_dir() and p.name.startswith("backup-")], reverse=True)
    if not backups:
        return []
    keep: set[Path] = set(backups[:keep_recent])
    days, weeks = set(), set()
    for p in backups:
        try:
            ts = p.name[len("backup-"):]
            dt = datetime.strptime(ts[:15], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        day = dt.strftime("%Y-%m-%d")
        week = dt.strftime("%G-W%V")
        if len(days) < keep_daily or day in days:
            if len(days) < keep_daily or day in days:
                keep.add(p); days.add(day)
        if len(weeks) < keep_weekly or week in weeks:
            keep.add(p); weeks.add(week)
    removed = []
    for p in backups:
        if p not in keep:
            shutil.rmtree(p, ignore_errors=True)
            removed.append(p.name)
    return removed


def run_backup(reason: str = "manual") -> dict:
    """执行一次完整备份，返回目录与清单信息。"""
    with _lock:
        ensure_dirs()
        root = backup_root()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = root / f"backup-{stamp}"
        suffix = 1
        while target.exists():
            suffix += 1
            target = root / f"backup-{stamp}-{suffix}"
        target.mkdir(parents=True)

        # 1) SQLite 一致性热备份（不锁库）
        db_copy = target / "app.db"
        conn = sqlite3.connect(DB_PATH)
        try:
            conn.execute("VACUUM INTO ?", (str(db_copy),))
        finally:
            conn.close()

        # 2) 核心内容可读 JSON
        core = export_core()
        core["reason"] = reason
        (target / "core.json").write_text(json.dumps(core, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3) 设置副本
        settings_path = DB_PATH.parent / "settings.json"
        if settings_path.is_file():
            shutil.copy2(settings_path, target / "settings.json")

        # 4) 清单
        manifest = {
            "version": 1,
            "created_at": db.now(),
            "reason": reason,
            "files": {p.name: {"bytes": p.stat().st_size, "sha256": _sha256(p)} for p in sorted(target.iterdir()) if p.is_file()},
            "tables": {k: len(v) for k, v in core["tables"].items()},
        }
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        removed = prune(root)
        return {"dir": str(target), "name": target.name, "manifest": manifest, "pruned": removed}


def list_backups() -> list[dict]:
    root = backup_root()
    items = []
    for p in sorted([p for p in root.iterdir() if p.is_dir() and p.name.startswith("backup-")], reverse=True):
        manifest_path = p / "manifest.json"
        manifest = {}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except ValueError:
                manifest = {}
        items.append({
            "name": p.name,
            "dir": str(p),
            "created_at": manifest.get("created_at", ""),
            "reason": manifest.get("reason", ""),
            "bytes": sum(f.get("bytes", 0) for f in (manifest.get("files") or {}).values()),
            "tables": manifest.get("tables") or {},
        })
    return items


def restore_backup(name: str) -> dict:
    """从备份恢复：先自动备份当前，再替换 app.db 与 settings。"""
    src = backup_root() / name
    if not src.is_dir() or not (src / "app.db").is_file():
        raise FileNotFoundError(name)
    run_backup("before-restore")
    # 关闭现有连接（短连接模型，线程安全由 db 锁保证）
    with db._lock:
        shutil.copy2(src / "app.db", DB_PATH)
        # 清理 WAL/SHM 残留
        for suffix in ("-wal", "-shm"):
            extra = Path(str(DB_PATH) + suffix)
            if extra.exists():
                extra.unlink()
        if (src / "settings.json").is_file():
            shutil.copy2(src / "settings.json", DB_PATH.parent / "settings.json")
    db.init_db()
    return {"restored": name}


def mark_saved() -> None:
    global _last_save
    _last_save = time.time()


def save_due() -> bool:
    settings = load_settings().get("backup") or {}
    if not settings.get("enabled", True):
        return False
    delay = float(settings.get("on_save_delay_seconds", 300))
    return _last_save > 0 and (time.time() - _last_save) >= delay
