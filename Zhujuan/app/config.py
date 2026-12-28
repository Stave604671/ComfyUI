"""全局路径与配置。所有数据落在项目根目录 data/ 下，便于整盘迁移。"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("ZHUJUAN_DATA", ROOT / "data")).resolve()
DB_PATH = DATA / "app.db"
BACKUPS = DATA / "backups"
LOGS = DATA / "logs"
ASSETS = DATA / "assets"
REFS = ASSETS / "refs"
MODELS = ROOT / "models"
SETTINGS_PATH = DATA / "settings.json"

DEFAULT_SETTINGS = {
    "site_name": "烛卷",
    "port": 8000,
    "backup": {
        "enabled": True,
        "on_save_delay_seconds": 300,
        "daily": True,
        "keep_recent": 20,
        "keep_daily": 7,
        "keep_weekly": 4,
        "dir": "",
    },
    "models": {
        "active": "qwen3.5-9b",
        "tools_enabled": True,
        "auto_unload": {"enabled": True, "free_mb_threshold": 700, "sustain_seconds": 15},
        "profiles": {
            "qwen3.5-9b": {
                "label": "Qwen3.5-9B（官方 · 日常推演）",
                "engine": "llama",
                "engine_label": "llama.cpp CUDA",
                "path": "D:/zhujuan/models/Qwen3.5-9B-Q5_K_M.gguf",
                "context": 65536,
                "context_min": 4096,
                "context_max": 131072,
                "context_step": 4096,
                "gpu_layers": 99,
                "temperature": 0.8,
                "tools": True,
                "disabled": False,
                "note": "主模型：5 候选试演、日常写作与抽取；默认 64K 上下文，可自由调",
            },
            "qwen3.8-27b": {
                "label": "Qwen3.8-27B（量化备选 · 高质量复盘）",
                "engine": "llama",
                "engine_label": "llama.cpp CUDA",
                "path": "D:/zhujuan/models/Qwen3.8-27B-Q3_K_M.gguf",
                "context": 8192,
                "context_min": 4096,
                "context_max": 16384,
                "context_step": 2048,
                "gpu_layers": 99,
                "temperature": 0.7,
                "thinking": False,
                "tools": True,
                "disabled": True,
                "note": "暂未下载权重，置灰；后续下载后启用（大纲/复盘/评审判官）",
            },
            "qwen4-35b-a3b": {
                "label": "Qwen4-35B-A3B（Strata 引擎 · 长上下文）",
                "engine": "strata",
                "engine_label": "Strata",
                "path": "D:/Strata/models/qwen4-35b-a3b",
                "context": 262144,
                "context_options": [16384, 131072, 262144],
                "tools": True,
                "disabled": False,
                "note": "本地 Strata 量化包；默认 256K 上下文，16K/128K 可选；可能吃满 CPU",
            },
        },
    },
    "video": {
        "root": "D:/comfyui/FreeVideo",
        "port": 8188,
        "quality": "light",
        "aspect": "16:9",
        "shot_seconds": 3,
        "quick_shots": 3,
        "demo_prompt": "一只橘猫在窗台上伸懒腰，阳光洒进来",
        "demo_width": 512,
        "demo_height": 288,
        "demo_seconds": 1.625,
        "release_after": True,
        "film_seconds": 1800,
        "film_max_seconds": 1800,
        "chapter_seconds": 120,
    },
}

# 宿主代理地址（容器里默认走 host.docker.internal；本机直接跑时可用 127.0.0.1）
AGENT_URL = os.environ.get("ZHUJUAN_AGENT_URL", "http://host.docker.internal:8765").rstrip("/")


def ensure_dirs() -> None:
    for p in (DATA, BACKUPS, LOGS, ASSETS, REFS, MODELS):
        p.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict:
    ensure_dirs()
    if SETTINGS_PATH.is_file():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except ValueError:
            saved = {}
    else:
        saved = {}
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    _merge(merged, saved)
    return merged


def save_settings(data: dict) -> dict:
    ensure_dirs()
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    _merge(merged, data)
    SETTINGS_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def _merge(base: dict, extra: dict) -> None:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
