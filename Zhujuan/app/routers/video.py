"""视频模型控制、demo 生成与作品文件流式播放（全部经宿主代理转发，后端不直接碰 FreeVideo）。"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .. import config, freevideo, model_manager, video_runner
from ..freevideo import VideoError

router = APIRouter(prefix="/video", tags=["video"])

DEMO_RUNS: dict[str, dict] = {}
DEMO_LOCK = threading.Lock()
DEMO_KEEP = 20


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _demo_update(run_id: str, **fields) -> None:
    with DEMO_LOCK:
        run = DEMO_RUNS.get(run_id)
        if run is not None:
            run.update(fields)
            run["updated_at"] = _now_text()


def _clamp_size(value, fallback: int) -> int:
    try:
        n = int(round(float(value) / 32.0)) * 32
    except (TypeError, ValueError):
        n = fallback
    return max(256, min(4096, n))


def _clamp_seconds(value, fallback: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        n = fallback
    return round(max(1.625, min(30.0, n)), 3)


def _demo_job(body: dict) -> dict:
    settings = config.load_settings()
    vcfg = settings.get("video") or {}
    default_prompt = vcfg.get("demo_prompt") or "一只橘猫在窗台上伸懒腰，阳光洒进来"
    prompt = str((body or {}).get("prompt") or "").strip() or default_prompt
    quality = str((body or {}).get("quality") or vcfg.get("quality") or "light")
    if quality not in ("light", "medium", "high", "max", "fast"):
        quality = "light"
    seconds = _clamp_seconds((body or {}).get("seconds"), float(vcfg.get("demo_seconds") or 1.625))
    job: dict = {
        "kind": "generate",
        "ref": "demo",
        "prompt": prompt,
        "seconds": seconds,
        "quality": quality,
        "seed": int(time.time()) % 100000000,
        "label": "demo",
        "metadata": {"source": "zhujuan-demo"},
        "release_gpu_after": False,
    }
    width = (body or {}).get("width")
    height = (body or {}).get("height")
    aspect = (body or {}).get("aspect")
    if width is not None and height is not None:
        job["width"] = _clamp_size(width, int(vcfg.get("demo_width") or 512))
        job["height"] = _clamp_size(height, int(vcfg.get("demo_height") or 288))
    elif aspect:
        job["aspect"] = str(aspect)
    else:
        job["width"] = _clamp_size(vcfg.get("demo_width") or 512, 512)
        job["height"] = _clamp_size(vcfg.get("demo_height") or 288, 288)
    return job


def _run_demo(run_id: str, job: dict, release_after: bool) -> None:
    def on_stage(stage: str, message: str) -> None:
        _demo_update(run_id, stage=stage, message=message)

    with video_runner.GPU_LOCK:
        try:
            _demo_update(run_id, status="running", stage="starting", message="准备视频模型")
            with DEMO_LOCK:
                run = DEMO_RUNS.get(run_id)
            if run is None:
                return
            video_runner.ensure_video_ready(on_stage)
            _demo_update(run_id, stage="submitting", message="提交 demo 任务")
            views = video_runner.submit_jobs([job])
            job_id = views[0].get("id")
            _demo_update(run_id, job_id=job_id, stage="running", message="生成中")
            while True:
                view = video_runner.job_view(job_id, 15)
                info = video_runner.summarize_job(view)
                _demo_update(
                    run_id,
                    phase=info.get("phase"),
                    fraction=info.get("fraction"),
                    elapsed_seconds=info.get("elapsed_seconds"),
                    remaining_seconds=info.get("remaining_seconds"),
                    message=info.get("notice") or info.get("phase") or "生成中",
                )
                status = info.get("status")
                if status in video_runner.DONE:
                    if status == "succeeded":
                        lib = video_runner.library_of(view)
                        if not lib:
                            _demo_update(run_id, status="error", stage="error", error="任务完成但没有返回作品位置")
                            return
                        _demo_update(
                            run_id,
                            status="done",
                            stage="done",
                            message="生成完成",
                            fraction=1.0,
                            library_id=lib["library_id"],
                            day=lib["day"],
                            run=lib["run"],
                            video=lib.get("video"),
                            video_seconds=lib.get("seconds"),
                            video_width=lib.get("width"),
                            video_height=lib.get("height"),
                            frames=lib.get("frames"),
                            remaining_seconds=0,
                        )
                    elif status == "cancelled":
                        _demo_update(run_id, status="error", stage="error", error=info.get("error") or "任务已取消")
                    else:
                        _demo_update(run_id, status="error", stage="error",
                                     error=info.get("error") or f"任务结束：{status}")
                    return
        except VideoError as exc:
            _demo_update(run_id, status="error", stage="error", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            _demo_update(run_id, status="error", stage="error", error=f"demo 生成失败：{exc}")
        finally:
            if release_after:
                try:
                    freevideo.release()
                except Exception:  # noqa: BLE001
                    pass


@router.get("/status")
def video_status():
    vs = freevideo.status()
    try:
        ms = model_manager.status()
    except Exception:  # noqa: BLE001
        ms = {}
    vs["gpu"] = ms.get("gpu") or {"available": False}
    vs["text"] = {
        "running": ms.get("running"),
        "active": ms.get("active"),
        "uplink": bool(ms.get("uplink")),
    }
    return vs


@router.post("/start")
def video_start():
    return freevideo.start()


@router.post("/stop")
def video_stop(payload: dict | None = None):
    return freevideo.stop(((payload or {}).get("reason")) or "user")


@router.post("/release")
def video_release():
    return freevideo.release()


@router.post("/demo")
def video_demo(payload: dict | None = None):
    body = payload or {}
    job = _demo_job(body)
    release_after = True if body.get("release_after") is None else bool(body.get("release_after"))
    run_id = uuid.uuid4().hex[:12]
    run = {
        "run_id": run_id,
        "status": "running",
        "stage": "queued",
        "message": "排队中",
        "phase": None,
        "fraction": 0.0,
        "elapsed_seconds": 0,
        "remaining_seconds": None,
        "error": "",
        "prompt": job["prompt"],
        "width": job.get("width"),
        "height": job.get("height"),
        "aspect": job.get("aspect"),
        "seconds": job["seconds"],
        "quality": job["quality"],
        "job_id": None,
        "library_id": "",
        "day": "",
        "run": "",
        "video": None,
        "video_seconds": None,
        "video_width": None,
        "video_height": None,
        "frames": None,
        "release_after": release_after,
        "started_at": _now_text(),
        "updated_at": _now_text(),
    }
    with DEMO_LOCK:
        DEMO_RUNS[run_id] = run
        if len(DEMO_RUNS) > DEMO_KEEP:
            old = sorted(DEMO_RUNS.values(), key=lambda r: r.get("started_at") or "", reverse=True)[DEMO_KEEP:]
            for item in old:
                if item.get("status") != "running":
                    DEMO_RUNS.pop(item["run_id"], None)
    threading.Thread(target=_run_demo, args=(run_id, job, release_after), daemon=True,
                     name=f"zj-demo-{run_id}").start()
    return {"ok": True, "run_id": run_id, "run": run}


@router.get("/demo/{run_id}")
def video_demo_status(run_id: str):
    with DEMO_LOCK:
        run = DEMO_RUNS.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="demo 记录不存在")
        return dict(run)


def _media_response(day: str, run: str, kind: str, request: Request):
    status, headers, resp, err = freevideo.open_library(day, run, kind, request.headers.get("range"))
    if err or resp is None:
        return JSONResponse(status_code=status or 502, content={"detail": err or "无法读取作品文件"})
    default_type = "image/jpeg" if kind == "thumbnail" else "video/mp4"
    media = headers.pop("Content-Type", None) or default_type

    def chunks():
        try:
            while True:
                data = resp.read(1 << 16)
                if not data:
                    break
                yield data
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass

    return StreamingResponse(chunks(), status_code=status or 200, headers=headers, media_type=media)


@router.api_route("/file/{day}/{run}", methods=["GET"])
def video_file(day: str, run: str, request: Request):
    return _media_response(day, run, "file", request)


@router.api_route("/thumbnail/{day}/{run}", methods=["GET"])
def video_thumbnail(day: str, run: str, request: Request):
    return _media_response(day, run, "thumbnail", request)
