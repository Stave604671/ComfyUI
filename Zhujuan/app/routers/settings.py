from __future__ import annotations

from fastapi import APIRouter

from .. import config, model_manager

router = APIRouter(tags=["settings"])


@router.get("/settings/model-profiles")
def model_profiles():
    settings = config.load_settings()
    return settings["models"]


@router.get("/settings/agent-url")
def agent_url():
    return {"url": config.AGENT_URL}


@router.put("/settings/model-profiles/active")
def set_active(payload: dict):
    settings = config.load_settings()
    name = (payload or {}).get("name")
    if name not in settings["models"]["profiles"]:
        raise ValueError("未知模型档位")
    if settings["models"]["profiles"][name].get("disabled"):
        raise ValueError("该模型暂未启用（权重未下载）")
    settings["models"]["active"] = name
    config.save_settings(settings)
    return settings["models"]


@router.put("/settings/model-options")
def set_model_options(payload: dict):
    """保存上下文长度 / 工具模式 / 自动卸载阈值等。"""
    settings = config.load_settings()
    models = settings["models"]
    data = payload or {}
    profile = data.get("profile")
    if profile:
        spec = models["profiles"].get(profile)
        if not spec:
            raise ValueError("未知模型档位")
        if "context" in data and data["context"] is not None:
            spec["context"] = int(data["context"])
    if "tools_enabled" in data:
        models["tools_enabled"] = bool(data["tools_enabled"])
    if isinstance(data.get("auto_unload"), dict):
        models["auto_unload"].update(data["auto_unload"])
        model_manager.push_auto_unload(models["auto_unload"])
    config.save_settings(settings)
    return models
