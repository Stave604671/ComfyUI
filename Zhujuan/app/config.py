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
        "profiles": {
            "qwen3.5-9b": {
                "label": "Qwen3.5-9B（官方 · 日常推演）",
                "engine": "llama.cpp",
                "path": "models/Qwen3.5-9B-Q5_K_M.gguf",
                "context": 16384,
                "gpu_layers": 99,
                "temperature": 0.8,
                "note": "主模型：5 候选试演、日常写作与抽取",
            },
            "qwen3.8-27b": {
                "label": "Qwen3.8-27B（量化备选 · 高质量复盘）",
                "engine": "llama.cpp",
                "path": "models/Qwen3.8-27B-Q3_K_M.gguf",
                "context": 8192,
                "gpu_layers": 99,
                "temperature": 0.7,
                "thinking": False,
                "note": "备用权重：大纲/复盘/评审判官，出片前卸载",
            },
            "qwen4-35b-a3b": {
                "label": "Qwen4-35B-A3B（Strata 引擎 · 长上下文）",
                "engine": "strata",
                "path": "（Strata 本地量化包，由 strata --serve 启动）",
                "context": 1048576,
                "note": "1M 上下文实验档；接口走 OpenAI 兼容 /v1",
            },
        },
    },
}


def ensure_dirs() -> None:
    for p in (DATA, BACKUPS, LOGS, ASSETS, MODELS):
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
