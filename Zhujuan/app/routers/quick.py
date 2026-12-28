"""快速生成接口：故事 → 图谱与分镜 → 角色参考图 → FreeVideo 成片 → 存为作品。"""
from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .. import film, quick
from ..freevideo import VideoError

router = APIRouter(prefix="/quick", tags=["quick"])


@router.get("")
def quick_list():
    return {"items": quick.list_runs()}


@router.get("/film/config")
def quick_film_config():
    return {"ok": True, **film.film_config()}


@router.post("/plan")
def quick_plan(payload: dict | None = None):
    body = payload or {}
    story = str(body.get("story") or "").strip()
    if not story:
        raise ValueError("先写点故事")
    title = str(body.get("title") or "").strip()
    mode = str(body.get("mode") or "quick").strip()
    if mode == "film":
        try:
            return film.create_film_run(story, title, body.get("target_seconds"), body.get("profile") or None,
                                        _opt_int(body.get("context")))
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    shots = body.get("shots")
    try:
        shots = int(shots) if shots is not None else None
    except (TypeError, ValueError):
        shots = None
    profile = body.get("profile") or None
    context = _opt_int(body.get("context"))
    try:
        return quick.create_run(story, title, shots, profile, context)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _opt_int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@router.get("/{run_id}")
def quick_detail(run_id: str):
    try:
        return quick.get_run(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.put("/{run_id}")
def quick_update(run_id: str, payload: dict | None = None):
    row = quick._get_row(run_id)
    if not row:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")
    try:
        if (row.get("kind") or "quick") == "film":
            return film.save_film_edits(run_id, payload or {})
        return quick.save_edits(run_id, payload or {})
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.post("/{run_id}/plan/continue")
def quick_plan_continue(run_id: str, payload: dict | None = None):
    body = payload or {}
    try:
        return film.resume_plan(run_id, body.get("profile") or None, _opt_int(body.get("context")))
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.delete("/{run_id}")
def quick_delete(run_id: str):
    try:
        return quick.delete_run(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.post("/{run_id}/video")
def quick_video(run_id: str, payload: dict | None = None):
    body = payload or {}
    release_after = body.get("release_after")
    row = quick._get_row(run_id)
    if not row:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")
    try:
        if (row.get("kind") or "quick") == "film":
            return film.start_film_video(run_id, None if release_after is None else bool(release_after))
        return quick.start_video(run_id, None if release_after is None else bool(release_after))
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.post("/{run_id}/save")
def quick_save(run_id: str):
    try:
        return quick.save_as_project(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


# ---------------------------------------------------------------- 角色参考图
@router.post("/{run_id}/refs")
async def quick_ref_upload(run_id: str, file: UploadFile = File(...), entity: str = Form(...),
                           label: str = Form("other")):
    data = await file.read()
    try:
        return quick.add_ref(run_id, entity, file.filename or "ref.png", data, label)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录或实体不存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{run_id}/refs/{ref_id}")
def quick_ref_file(run_id: str, ref_id: str):
    path = quick.ref_file_path(run_id, ref_id)
    if path is None:
        raise HTTPException(status_code=404, detail="参考图不存在")
    media_type = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                  ".webp": "image/webp"}.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.post("/{run_id}/refs/generate")
def quick_ref_generate(run_id: str, payload: dict | None = None):
    body = payload or {}
    entity = str(body.get("entity") or "").strip()
    face = body.get("face")
    try:
        return quick.generate_refs(run_id, entity, None if face is None else bool(face))
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录或实体不存在")


@router.post("/{run_id}/refs/cancel")
def quick_ref_cancel(run_id: str, payload: dict | None = None):
    entity = str((payload or {}).get("entity") or "").strip()
    try:
        return quick.cancel_refs(run_id, entity)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.post("/{run_id}/refs/confirm")
def quick_ref_confirm(run_id: str, payload: dict | None = None):
    body = payload or {}
    entity = str(body.get("entity") or "").strip()
    ref_id = str(body.get("ref_id") or "").strip()
    if not ref_id:
        raise HTTPException(status_code=400, detail="缺少参考图编号")
    try:
        return quick.confirm_ref(run_id, entity, ref_id, bool(body.get("confirmed", True)))
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录、实体或参考图不存在")


@router.delete("/{run_id}/refs")
def quick_ref_delete(run_id: str, entity: str = "", ref_id: str = ""):
    try:
        return quick.delete_ref(run_id, entity.strip(), ref_id.strip())
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录、实体或参考图不存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
