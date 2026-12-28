"""FreeVideo 接入：所有视频控制与任务都经宿主代理 /freevideo/* 转发，后端不直接碰 FreeVideo 进程。"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import config

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RUN_RE = re.compile(r"^[0-9a-f]{32}$")


class VideoError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, details=None):
        super().__init__(message)
        self.status = status
        self.details = details


def _decode(raw: bytes):
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        return {"raw": raw.decode("utf-8", "replace")[:500]}


def _agent_request(method: str, path: str, payload: dict | None = None, timeout: float = 300.0) -> tuple[int, dict]:
    url = config.AGENT_URL + path
    data = None
    headers: dict[str, str] = {}
    if method in ("POST", "PUT", "PATCH"):
        data = json.dumps(payload if payload is not None else {}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = _decode(resp.read())
            return resp.status, body if isinstance(body, dict) else {"data": body}
    except urllib.error.HTTPError as exc:
        body = _decode(exc.read())
        return exc.code, body if isinstance(body, dict) else {"data": body}
    except Exception as exc:  # noqa: BLE001
        raise VideoError(f"宿主代理未运行或不可达（{config.AGENT_URL}）：{exc}") from exc


def status() -> dict:
    try:
        code, data = _agent_request("GET", "/freevideo/status", timeout=10)
    except VideoError as exc:
        return {"ok": False, "agent_unreachable": True, "installed": False, "running": False, "error": str(exc)}
    if code >= 400:
        return {"ok": False, "installed": False, "running": False,
                "error": "宿主代理没有 /freevideo/* 路由，请重启 host_agent.py 到新版本"}
    result = dict(data)
    result.setdefault("ok", True)
    result.setdefault("installed", False)
    result.setdefault("running", False)
    return result


def start() -> dict:
    try:
        code, data = _agent_request("POST", "/freevideo/start", {}, timeout=360)
    except VideoError as exc:
        return {"ok": False, "error": str(exc)}
    if code >= 400:
        data.setdefault("ok", False)
        data.setdefault("error", f"FreeVideo 启动失败（HTTP {code}）")
    return data


def stop(reason: str = "user") -> dict:
    try:
        code, data = _agent_request("POST", "/freevideo/stop", {"reason": reason}, timeout=60)
    except VideoError as exc:
        return {"ok": False, "error": str(exc)}
    if code >= 400:
        data.setdefault("ok", False)
    return data


def release() -> dict:
    try:
        code, data = _agent_request("POST", "/freevideo/release", {}, timeout=90)
    except VideoError as exc:
        return {"ok": False, "error": str(exc)}
    if code >= 400:
        data.setdefault("ok", False)
    return data


def api(method: str, path: str, payload: dict | None = None, timeout: float = 300.0) -> dict:
    """调用 FreeVideo Agent API（/api/v1/...），错误统一转成 VideoError。"""
    try:
        code, data = _agent_request(method, "/freevideo/api/v1" + path,
                                    payload if method != "GET" else None, timeout=timeout)
    except VideoError as exc:
        raise VideoError(str(exc)) from exc
    if code >= 400 or data.get("error"):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code") or f"FreeVideo HTTP {code}"
            details = err.get("details") or []
            if isinstance(details, list):
                extra = [str(d.get("message")) for d in details[:4] if isinstance(d, dict) and d.get("message")]
                if extra:
                    msg += "：" + "；".join(extra)
        else:
            msg = str(err or data.get("detail") or f"FreeVideo HTTP {code}")
        raise VideoError(msg, code, data)
    return data


def check_id(day: str, run: str) -> bool:
    return bool(DAY_RE.fullmatch(day or "") and RUN_RE.fullmatch(run or ""))


def open_library(day: str, run: str, kind: str = "file", range_header: str | None = None):
    """打开作品文件/缩略图流，返回 (HTTP 状态, 透传响应头, 上游响应对象或 None, 错误信息)。"""
    if not check_id(day, run):
        return 400, {}, None, "非法的作品编号"
    suffix = "thumbnail" if kind == "thumbnail" else "file"
    url = f"{config.AGENT_URL}/freevideo/api/v1/library/{day}/{run}/{suffix}"
    headers = {"Accept": "*/*"}
    if range_header:
        headers["Range"] = range_header
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        resp = urllib.request.urlopen(req, timeout=700)
    except urllib.error.HTTPError as exc:
        body = _decode(exc.read())
        err = body.get("error")
        msg = err.get("message") if isinstance(err, dict) else (err or f"FreeVideo HTTP {exc.code}")
        return exc.code, {}, None, str(msg or f"FreeVideo HTTP {exc.code}")
    except Exception as exc:  # noqa: BLE001
        return 502, {}, None, f"宿主代理未运行或不可达：{exc}"
    out: dict[str, str] = {}
    for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                 "Content-Disposition", "Cache-Control", "ETag", "Last-Modified"):
        value = resp.headers.get(name)
        if value:
            out[name] = value
    return resp.status, out, resp, None
