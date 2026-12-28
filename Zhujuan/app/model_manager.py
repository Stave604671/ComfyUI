"""模型管理：后端不直接碰 GPU/进程，通过宿主机上的 agent（scripts/host_agent.py）启动、卸载、看显存。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import config


def _agent(method: str, path: str, payload: dict | None = None, timeout: float = 300.0) -> dict:
    url = config.AGENT_URL + path
    data = json.dumps(payload or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": f"agent HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "agent_unreachable": True, "error": f"宿主代理未运行或不可达（{config.AGENT_URL}）：{exc}"}


def status() -> dict:
    settings = config.load_settings()
    models = settings.get("models") or {}
    result = _agent("GET", "/status", timeout=8)
    if not result.get("ok") and result.get("agent_unreachable"):
        result = {
            "ok": False,
            "agent_uplink": False,
            "error": result.get("error"),
            "running": None,
            "gpu": {"available": False},
        }
    result["uplink"] = bool(result.get("ok"))
    result["active"] = models.get("active")
    result["tools_enabled"] = bool(models.get("tools_enabled", True))
    result["profiles"] = models.get("profiles") or {}
    result["auto_unload_settings"] = models.get("auto_unload") or {}
    return result


def start(profile: str, context: int | None = None) -> dict:
    settings = config.load_settings()
    models = settings.get("models") or {}
    profiles = models.get("profiles") or {}
    spec = profiles.get(profile)
    if not spec:
        return {"ok": False, "error": f"未知模型档位：{profile}"}
    if spec.get("disabled"):
        return {"ok": False, "error": "该模型暂未启用（权重未下载）"}
    ctx = int(context if context is not None else spec.get("context", 65536))
    if spec.get("engine") == "strata":
        options = spec.get("context_options") or [16384, 131072, 262144]
        if ctx not in options:
            ctx = sorted(options, key=lambda x: abs(x - ctx))[0]
        payload = {"engine": "strata", "model": profile, "ctx": ctx,
                   "auto_unload": models.get("auto_unload")}
    else:
        lo, hi = int(spec.get("context_min", 4096)), int(spec.get("context_max", 131072))
        ctx = max(lo, min(hi, ctx))
        payload = {
            "engine": "llama", "model": profile, "ctx": ctx,
            "gpu_layers": int(spec.get("gpu_layers", 99)),
            "mmproj": True,
            "auto_unload": models.get("auto_unload"),
        }
    result = _agent("POST", "/start", payload, timeout=660)
    if result.get("ok"):
        # 记住用户选的上下文长度与当前档位
        settings["models"]["active"] = profile
        settings["models"]["profiles"][profile]["context"] = ctx
        config.save_settings(settings)
    return result


def stop(reason: str = "user") -> dict:
    return _agent("POST", "/stop", {"reason": reason}, timeout=30)


def gpu() -> dict:
    return _agent("GET", "/gpu", timeout=6)


def push_auto_unload(cfg: dict) -> None:
    """把自动卸载策略同步给宿主代理；代理不在线时忽略（启动模型时会再带一次）。"""
    _agent("POST", "/auto-unload", cfg, timeout=6)
