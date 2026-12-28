"""文本模型与 FreeVideo 的单通道 GPU 协调 + 视频任务轮询辅助（快速生成与设置页 demo 共用）。"""
from __future__ import annotations

import re
import threading
import time

from . import freevideo, model_manager
from .freevideo import VideoError

# 单通道 GPU：同一时刻只跑一个视频生成流程（快速生成 / demo），避免文本与视频抢显存
GPU_LOCK = threading.Lock()

ACTIVE = ("waiting", "queued", "running", "cancelling")
DONE = ("succeeded", "failed", "cancelled", "interrupted")
LIB_URL_RE = re.compile(r"/library/(\d{4}-\d{2}-\d{2})/([0-9a-f]{32})/file")


def stage_log(log, message: str) -> None:
    if log:
        try:
            log(message)
        except Exception:  # noqa: BLE001
            pass


def stop_text_model(reason: str = "video", wait: float = 30.0) -> None:
    """卸载文本模型并等它真正退出（llama-server 退出后显存才释放）。"""
    st = model_manager.status()
    if not st.get("running"):
        return
    model_manager.stop(reason)
    deadline = time.time() + wait
    while time.time() < deadline:
        cur = model_manager.status()
        if not cur.get("running"):
            return
        time.sleep(0.5)


def ensure_video_ready(on_stage=None, log=None) -> dict:
    """停文本模型 → 确认 FreeVideo 已安装 → 启动页面服务并等到 Agent 就绪。"""
    if on_stage:
        on_stage("stopping_text", "卸载文本模型，让出显存")
    stage_log(log, "卸载文本模型，让出显存")
    stop_text_model("video")
    if on_stage:
        on_stage("starting_video", "载入视频模型（FreeVideo）")
    stage_log(log, "载入视频模型（FreeVideo）")
    fs = freevideo.status()
    if not fs.get("installed"):
        raise VideoError(fs.get("problem") or "FreeVideo 尚未安装完成（先完成 FreeVideo setup）")
    if not (fs.get("running") and fs.get("ready")):
        res = freevideo.start()
        if not res.get("ok"):
            raise VideoError(res.get("error") or "FreeVideo 启动失败")
        if res.get("ready") is False:
            raise VideoError("FreeVideo 未就绪：" + str(res.get("problem") or "未知原因"))
    return freevideo.status()


def submit_jobs(jobs: list[dict]) -> list[dict]:
    data = freevideo.api("POST", "/jobs", {"jobs": jobs}, timeout=180)
    views = data.get("jobs") or ([data["job"]] if data.get("job") else [])
    if len(views) != len(jobs):
        raise VideoError("FreeVideo 返回的任务数量与提交不一致")
    return views


def job_view(job_id: str, wait: float = 0) -> dict:
    suffix = f"?wait={max(0, int(wait))}" if wait else ""
    data = freevideo.api("GET", f"/jobs/{job_id}{suffix}", timeout=60)
    return data.get("job") or data


def cancel_job(job_id: str) -> None:
    try:
        freevideo.api("POST", f"/jobs/{job_id}/cancel", {}, timeout=30)
    except Exception:  # noqa: BLE001
        pass


def summarize_job(view: dict | None) -> dict:
    view = view or {}
    progress = view.get("progress") or {}
    result = view.get("result") or {}
    err = view.get("error")
    if isinstance(err, dict):
        err_msg, err_code = err.get("message") or err.get("code"), err.get("code")
    elif err:
        err_msg, err_code = str(err), None
    else:
        err_msg, err_code = None, None
    return {
        "id": view.get("id"),
        "kind": view.get("kind"),
        "status": view.get("status"),
        "label": view.get("label"),
        "phase": progress.get("phase"),
        "fraction": progress.get("fraction"),
        "elapsed_seconds": progress.get("elapsed_seconds"),
        "remaining_seconds": progress.get("remaining_seconds"),
        "error": err_msg,
        "error_code": err_code,
        "library_id": result.get("library_id"),
        "video": result.get("video"),
        "seconds": result.get("seconds"),
        "width": result.get("width"),
        "height": result.get("height"),
        "frames": result.get("frames"),
        "waiting_for": view.get("waiting_for"),
        "notice": view.get("notice") or result.get("level_note"),
    }


def library_of(view: dict | None) -> dict | None:
    """从已完成任务的 result 提取成片位置 (day, run)。"""
    view = view or {}
    res = view.get("result") or {}
    lid = res.get("library_id")
    video = res.get("video") or {}
    if not lid:
        url = video.get("url") or ""
        found = LIB_URL_RE.search(url)
        if found:
            lid = f"{found.group(1)}/{found.group(2)}"
    if not isinstance(lid, str) or "/" not in lid:
        return None
    day, run = lid.split("/", 1)
    if not freevideo.check_id(day, run):
        return None
    return {
        "library_id": lid,
        "day": day,
        "run": run,
        "video": video,
        "seconds": res.get("seconds"),
        "width": res.get("width"),
        "height": res.get("height"),
        "frames": res.get("frames"),
        "has_audio": res.get("has_audio"),
    }
