from __future__ import annotations

from fastapi import APIRouter

from .. import config

router = APIRouter(tags=["settings"])


@router.get("/settings/model-profiles")
def model_profiles():
    settings = config.load_settings()
    return settings["models"]


@router.put("/settings/model-profiles/active")
def set_active(payload: dict):
    settings = config.load_settings()
    name = (payload or {}).get("name")
    if name not in settings["models"]["profiles"]:
        raise ValueError("未知模型档位")
    settings["models"]["active"] = name
    config.save_settings(settings)
    return settings["models"]
