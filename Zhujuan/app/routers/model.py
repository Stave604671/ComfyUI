from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import inference, model_manager

router = APIRouter(prefix="/model", tags=["model"])


@router.get("/status")
def model_status():
    return model_manager.status()


@router.post("/start")
def model_start(payload: dict):
    profile = (payload or {}).get("profile") or ""
    context = (payload or {}).get("context")
    return model_manager.start(profile, context)


@router.post("/stop")
def model_stop(payload: dict | None = None):
    return model_manager.stop(((payload or {}).get("reason")) or "user")


@router.get("/gpu")
def model_gpu():
    return model_manager.gpu()


@router.post("/health")
def model_health(payload: dict | None = None):
    """载入并测试文本模型健康：必要时先启动，再发一句短提示确认能回复。"""
    profile = (payload or {}).get("profile") or None
    context = (payload or {}).get("context")
    return model_manager.health(profile, context)


@router.post("/chat")
def model_chat(payload: dict):
    """通用对话/推演入口：自动做 harness 式上下文压缩。"""
    messages = (payload or {}).get("messages") or []
    if not messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    try:
        return inference.chat(
            messages,
            temperature=float((payload or {}).get("temperature", 0.7)),
            max_tokens=(payload or {}).get("max_tokens"),
            response_format=(payload or {}).get("response_format"),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
