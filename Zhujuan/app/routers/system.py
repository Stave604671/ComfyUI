from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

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


@router.post("/backup/export-sql")
def export_sql(payload: dict | None = None):
    """现场导出当前库的 SQL 并返回 zip 下载地址（也可传 {name} 导出指定备份的 SQL）。"""
    name = (payload or {}).get("name") or ""
    try:
        zip_path = backup.export_sql_zip(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="backup not found")
    return {"name": zip_path.name, "url": f"/api/backup/sql-zip/{zip_path.name}"}


@router.get("/backup/sql-zip/{name}")
def sql_zip(name: str):
    p = backup.backup_root() / "_exports" / Path(name).name
    if not p.is_file():
        raise HTTPException(status_code=404, detail="sql zip not found")
    return FileResponse(str(p), media_type="application/zip", filename=p.name)


@router.post("/backup/{name}/sql-zip")
def backup_sql_zip(name: str):
    """为某次备份生成 SQL 压缩包（旧备份现场补导），返回下载地址。"""
    try:
        zip_path = backup.export_sql_zip(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="backup not found")
    return {"name": zip_path.name, "url": f"/api/backup/sql-zip/{zip_path.name}"}


@router.post("/backup/import-sql")
async def import_sql(file: UploadFile = File(...)):
    """上传 SQL 压缩包（zip）并导入；导入前自动备份当前库。"""
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="请上传 .zip（内含 schema.sql / all.sql）")
    tmp_dir = backup.backup_root() / "_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / Path(file.filename or "upload.zip").name
    tmp_path.write_bytes(await file.read())
    try:
        result = backup.import_sql_zip(tmp_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"导入失败：{exc}")
    finally:
        tmp_path.unlink(missing_ok=True)
    return result


@router.get("/settings")
def get_settings():
    return config.load_settings()


@router.put("/settings")
def put_settings(payload: dict):
    return config.save_settings(payload or {})
