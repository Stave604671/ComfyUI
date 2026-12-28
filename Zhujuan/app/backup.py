"""自动本地备份：SQLite 热备份 + 核心内容 JSON 导出 + SHA-256 清单。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from .config import BACKUPS, DB_PATH, ensure_dirs, load_settings
from . import db, sql_dump

_lock = threading.Lock()
_last_save = 0.0

CORE_TABLES = [
    "projects", "volumes", "chapters", "chapter_versions", "outline_nodes",
    "entities", "relations", "events", "quick_runs",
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

        # 3.5) SQL 导出（schema.sql + tables/*.sql + all.sql，便于新环境按 SQL 初始化）
        try:
            sql_info = sql_dump.dump_to_dir(target / "sql")
        except Exception:
            sql_info = {"dir": "", "files": []}

        # 4) 清单
        manifest = {
            "version": 1,
            "created_at": db.now(),
            "reason": reason,
            "files": {p.name: {"bytes": p.stat().st_size, "sha256": _sha256(p)} for p in sorted(target.iterdir()) if p.is_file()},
            "sql_files": sql_info.get("files", []),
            "tables": {k: len(v) for k, v in core["tables"].items()},
        }
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        removed = prune(root)
        return {"dir": str(target), "name": target.name, "manifest": manifest, "pruned": removed}


def backup_sql_dir(name: str) -> Path:
    d = backup_root() / name / "sql"
    if not d.is_dir():
        # 旧备份没有 sql 目录时，按当前库现场导出一份
        sql_dump.dump_to_dir(d)
    return d


def export_sql_zip(name: str = "") -> Path:
    """把某次备份的 SQL 目录打成 zip，供设置页下载；name 为空则现场导出一份最新库。"""
    exports = backup_root() / "_exports"
    exports.mkdir(parents=True, exist_ok=True)
    if name:
        src = backup_sql_dir(name)
    else:
        src = exports / f"sql-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        sql_dump.dump_to_dir(src)
    zip_path = exports / (src.name if src.name.startswith("sql-") else f"sql-{src.parent.name}") 
    zip_path = zip_path.with_suffix(".zip")
    sql_dump.zip_dir(src, zip_path)
    return zip_path


def import_sql_zip(zip_path: Path) -> dict:
    """导入 SQL 压缩包：先备份当前库，再清空业务表并按 SQL 重建。"""
    run_backup("before-sql-import")
    tmp = backup_root() / "_imports" / datetime.now().strftime("%Y%m%d-%H%M%S")
    sql_dump.extract_zip(zip_path, tmp)
    result = sql_dump.import_from_dir(tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    return result


def import_sql_path(path: str) -> dict:
    """启动时/脚本导入：path 可以是 .sql 文件、含 all.sql 的目录，或 zip 包。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(path)
    if p.suffix.lower() == ".zip":
        return import_sql_zip(p)
    return sql_dump.import_from_dir(p)


def maybe_import_on_startup() -> dict | None:
    """环境变量 ZHUJUAN_IMPORT_SQL 指定 SQL 文件/目录/zip：库为空时自动导入（容器首次启动迁移用）。"""
    raw = (os.environ.get("ZHUJUAN_IMPORT_SQL") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.exists():
        return {"skipped": True, "reason": f"not found: {raw}"}
    if p.is_dir():
        has_sql = (p / "all.sql").is_file() or (p / "schema.sql").is_file() or any(p.glob("*.zip"))
        # 也允许把 zip 放在目录里；若只有零个文件就跳过
        if not has_sql:
            return {"skipped": True, "reason": "no sql/zip in import dir"}
        if not (p / "all.sql").is_file() and not (p / "schema.sql").is_file():
            zips = sorted(p.glob("*.zip"))
            p = zips[0]
    counts = sql_dump._counts()
    if counts.get("projects", 0) > 0:
        return {"skipped": True, "reason": "database not empty", "projects": counts["projects"]}
    if p.suffix.lower() == ".zip":
        tmp = backup_root() / "_imports" / ("startup-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        sql_dump.extract_zip(p, tmp)
        result = sql_dump.import_from_dir(tmp)
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        result = sql_dump.import_from_dir(p)
    result["startup_import"] = True
    return result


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
