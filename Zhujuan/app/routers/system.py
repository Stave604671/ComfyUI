from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import backup, config, db

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"ok": True, "app": "zhujuan", "db": str(db.db_file()), "version": "0.1.0"}


@router.get("/backup/list")
def backup_list():
    return {"items": backup.list_backups(), "dir": str(backup.backup_root())}


@router.post("/backup/run")
def backup_run():
    return backup.run_backup("manual")


@router.post("/backup/restore")
def backup_restore(payload: dict):
    name = (payload or {}).get("name") or ""
    try:
        return backup.restore_backup(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="backup not found")


@router.get("/settings")
def get_settings():
    return config.load_settings()


@router.put("/settings")
def put_settings(payload: dict):
    return config.save_settings(payload or {})
