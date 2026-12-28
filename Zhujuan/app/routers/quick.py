"""快速生成接口：故事 → 图谱与分镜 → FreeVideo 成片 → 存为作品。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import quick
from ..freevideo import VideoError

router = APIRouter(prefix="/quick", tags=["quick"])


@router.get("")
def quick_list():
    return {"items": quick.list_runs()}


@router.post("/plan")
def quick_plan(payload: dict | None = None):
    body = payload or {}
    story = str(body.get("story") or "").strip()
    if not story:
        raise ValueError("先写点故事")
    title = str(body.get("title") or "").strip()
    shots = body.get("shots")
    try:
        shots = int(shots) if shots is not None else None
    except (TypeError, ValueError):
        shots = None
    profile = body.get("profile") or None
    context = body.get("context")
    try:
        context = int(context) if context is not None else None
    except (TypeError, ValueError):
        context = None
    try:
        return quick.create_run(story, title, shots, profile, context)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/{run_id}")
def quick_detail(run_id: str):
    try:
        return quick.get_run(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.put("/{run_id}")
def quick_update(run_id: str, payload: dict | None = None):
    try:
        return quick.save_edits(run_id, payload or {})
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
    try:
        return quick.start_video(run_id, None if release_after is None else bool(release_after))
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")


@router.post("/{run_id}/save")
def quick_save(run_id: str):
    try:
        return quick.save_as_project(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="快速生成记录不存在")
