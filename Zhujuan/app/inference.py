"""模型推理调用 + harness 风格的自动上下文压缩。

所有请求走宿主代理的 /v1/chat/completions（由代理转发给当前运行的引擎）。
上下文接近上限时，自动把较早的对话压成摘要（保持 system 与近期消息），避免越界报错。
"""
from __future__ import annotations

import json
import urllib.request

from . import config, model_manager


def _estimate_tokens(text: str) -> int:
    """粗略估算：中文约 1 字 ≈ 0.65 token，英文约 4 字符 ≈ 1 token；取偏大值更安全。"""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk * 0.75 + other / 3.2) + 8


def messages_tokens(messages: list[dict]) -> int:
    return sum(_estimate_tokens(str(m.get("content") or "")) + 6 for m in messages)


def running_context() -> tuple[dict | None, int]:
    st = model_manager.status()
    running = st.get("running") if isinstance(st, dict) else None
    ctx = int(running.get("ctx") or 16384) if running else 0
    return st, ctx


def raw_chat(messages: list[dict], temperature: float = 0.7, max_tokens: int | None = None,
             response_format: dict | None = None, timeout: float = 600) -> dict:
    """调用当前运行模型的 /v1/chat/completions。"""
    payload: dict = {"messages": messages, "temperature": temperature, "stream": False}
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if response_format:
        payload["response_format"] = response_format
    req = urllib.request.Request(
        config.AGENT_URL + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body).get("error", {}).get("message") or body
        except Exception:  # noqa: BLE001
            msg = body
        raise RuntimeError(f"模型返回错误 {exc.code}：{msg[:300]}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"调用模型失败：{exc}") from exc


def _summarize(older: list[dict], max_tokens: int = 700) -> str:
    """让模型把旧对话压成摘要（harness 式 compact）。模型不可用时退化为截断拼接。"""
    joined = "\n".join(f"[{m.get('role')}] {str(m.get('content') or '')[:4000]}" for m in older)
    prompt = (
        "请把下面较早的对话压缩成一份中文要点摘要，保留人物/设定/事件/未完成事项等会影响后续写作的关键信息，"
        "不要评论，不超过 400 字：\n\n" + joined
    )
    try:
        r = raw_chat([{"role": "user", "content": prompt}], temperature=0.2, max_tokens=max_tokens, timeout=180)
        text = (r.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        if text.strip():
            return text.strip()
    except Exception:  # noqa: BLE001
        pass
    return joined[:2000]


def compact_messages(messages: list[dict], ctx: int, threshold: float = 0.7, keep_recent: int = 6) -> tuple[list[dict], bool]:
    """若估算 token 超过 ctx*threshold，把中间较早的消息压成一条摘要，返回 (新消息, 是否压缩过)。"""
    if ctx <= 0 or messages_tokens(messages) <= ctx * threshold:
        return messages, False
    system = [m for m in messages if m.get("role") == "system"]
    convo = [m for m in messages if m.get("role") != "system"]
    if len(convo) <= keep_recent + 1:
        return messages, False
    older, recent = convo[:-keep_recent], convo[-keep_recent:]
    summary = _summarize(older)
    compacted = system + [{"role": "user", "content": "【前情摘要（自动压缩）】\n" + summary}] + recent
    # 仍然超限则继续截短摘要/丢弃更早的 recent
    while messages_tokens(compacted) > ctx * threshold and len(compacted) > len(system) + 2:
        compacted = compacted[:len(system)] + compacted[len(system) + 1:]
    return compacted, True


def chat(messages: list[dict], temperature: float = 0.7, max_tokens: int | None = None,
         response_format: dict | None = None) -> dict:
    """对外统一入口：自动按当前运行模型上下文做压缩后再调用。"""
    settings = config.load_settings()
    active = settings["models"].get("active")
    spec = settings["models"]["profiles"].get(active, {})
    st, ctx = running_context()
    if not st or not st.get("running"):
        raise RuntimeError("还没有启动模型：请先在「设置 → 文本模型」里点「启动」")
    messages = list(messages)
    # 工具模式：把工具开关作为一个 system 提示交给模型（llama-server 端同时带 --tools）
    if settings["models"].get("tools_enabled", True):
        messages = [{"role": "system", "content": "工具模式已开启；需要时可按工具调用规范调用工具。"}] + messages
    messages, compacted = compact_messages(messages, ctx or int(spec.get("context", 16384)))
    result = raw_chat(messages, temperature=temperature, max_tokens=max_tokens, response_format=response_format)
    result["_meta"] = {"context": ctx, "compacted": compacted}
    return result
