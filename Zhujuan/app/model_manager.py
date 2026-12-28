"""模型管理：后端不直接碰 GPU/进程，通过宿主机上的 agent（scripts/host_agent.py）启动、卸载、看显存。"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from . import config, freevideo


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
    # 单通道 GPU：文本模型启动前先让 FreeVideo 释放显存（服务没运行或没装时是空操作）
    freevideo.release()
    result = _agent("POST", "/start", payload, timeout=660)
    if result.get("ok"):
        # 记住用户选的上下文长度与当前档位
        settings["models"]["active"] = profile
        settings["models"]["profiles"][profile]["context"] = ctx
        config.save_settings(settings)
    return result


def ensure_text(profile: str | None = None, context: int | None = None) -> dict:
    """确保文本模型正在运行：没运行就启动，运行的是别的档位就先卸载再启动。"""
    settings = config.load_settings()
    models = settings.get("models") or {}
    target = profile or models.get("active") or ""
    spec = (models.get("profiles") or {}).get(target)
    if not spec:
        return {"ok": False, "error": f"未知模型档位：{target}", "model": target}
    if spec.get("disabled"):
        return {"ok": False, "error": "该模型暂未启用（权重未下载）", "model": target}
    st = status()
    if not st.get("uplink"):
        return {"ok": False, "error": st.get("error") or "宿主代理未连接", "model": target}
    running = st.get("running") or {}
    if running.get("model") == target:
        return {"ok": True, "model": target, "started": False, "running": running}
    if running:
        stop("switch")
    result = start(target, context if context is not None else spec.get("context"))
    if not result.get("ok"):
        return {"ok": False, "model": target, "error": result.get("error") or "模型启动失败",
                "log_tail": result.get("log_tail")}
    return {"ok": True, "model": target, "started": True, "running": result.get("running")}


def health(profile: str | None = None, context: int | None = None) -> dict:
    """载入并测试文本模型：确保在跑（必要时启动/切换），发一句短提示测延迟和回复。"""
    from . import inference

    settings = config.load_settings()
    models = settings["models"]
    target = profile or models.get("active") or ""
    spec = (models.get("profiles") or {}).get(target)
    if not spec:
        raise ValueError(f"未知模型档位：{target}")
    if spec.get("disabled"):
        raise ValueError("该模型暂未启用（权重未下载）")
    loaded = ensure_text(target, context)
    if not loaded.get("ok"):
        return {"ok": False, "model": target, "started": False, "error": loaded.get("error") or "模型启动失败",
                "log_tail": loaded.get("log_tail")}
    t0 = time.perf_counter()
    try:
        result = inference.raw_chat(
            [{"role": "user", "content": "只回复四个字：模型健康"}],
            temperature=0, max_tokens=24, timeout=180,
        )
    except RuntimeError as exc:
        return {"ok": False, "model": target, "started": bool(loaded.get("started")),
                "latency_ms": round((time.perf_counter() - t0) * 1000), "error": str(exc)}
    latency_ms = round((time.perf_counter() - t0) * 1000)
    reply = ((result.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {
        "ok": bool(reply.strip()),
        "model": target,
        "label": spec.get("label") or target,
        "started": bool(loaded.get("started")),
        "latency_ms": latency_ms,
        "reply": reply.strip(),
        "gpu": gpu(),
    }


def stop(reason: str = "user") -> dict:
    return _agent("POST", "/stop", {"reason": reason}, timeout=30)


def gpu() -> dict:
    return _agent("GET", "/gpu", timeout=6)


def push_auto_unload(cfg: dict) -> None:
    """把自动卸载策略同步给宿主代理；代理不在线时忽略（启动模型时会再带一次）。"""
    _agent("POST", "/auto-unload", cfg, timeout=6)
