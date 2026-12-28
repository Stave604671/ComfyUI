"""烛卷宿主代理（在 Windows 本机运行，不在容器里）。

职责：
  * 管理本地推理引擎进程：llama.cpp llama-server（Qwen3.5-9B）、Strata（Qwen4-35B-A3B）
  * 定时用 nvidia-smi 采集 GPU 状态，供后端/前端轮询
  * 显存吃紧（空闲显存低于阈值）并持续一段时间时，自动卸载正在运行的模型

用法：
  python scripts/host_agent.py --host 0.0.0.0 --port 8765
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LLAMA_DIR = Path(os.environ.get("ZHUJUAN_LLAMA_DIR", r"D:\zhujuan\llama\bin"))
LLAMA_SERVER = LLAMA_DIR / "llama-server.exe"
MODEL_DIR = Path(os.environ.get("ZHUJUAN_MODELS", r"D:\zhujuan\models"))
STRATA_CMD = Path(os.environ.get("ZHUJUAN_STRATA_CMD", r"D:\Strata\control\bin\strata.cmd"))
STRATA_PROFILE_DIR = Path(os.environ.get(
    "ZHUJUAN_STRATA_PROFILES", Path(os.environ.get("LOCALAPPDATA", "")) / "Strata" / "launch"))

LLAMA_PORT = int(os.environ.get("ZHUJUAN_LLAMA_PORT", "8081"))
STRATA_PROFILES = {16384: "compact-16k", 131072: "compact-128k", 262144: "compact-256k"}

# llama.cpp 可启动的本地模型（qwen3.8-27b 暂未下载）
LLAMA_MODELS = {
    "qwen3.5-9b": {
        "model": MODEL_DIR / "Qwen3.5-9B-Q5_K_M.gguf",
        "mmproj": MODEL_DIR / "mmproj-F16.gguf",
        "alias": "qwen3.5-9b",
        "default_ctx": 65536,
    },
}

LOCK = threading.RLock()
STATE: dict = {
    "running": None,        # {"engine","model","pid","port","ctx","started_at","api_key","log"}
    "last_stop": None,      # {"at","reason","model"}
    "gpu": {"available": False},
    "auto_unload": {"enabled": True, "free_mb_threshold": 700, "sustain_seconds": 15},
    "agent_started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
}
_GPU_LOW_SINCE = [0.0]


# ---------------------------------------------------------------- GPU 采集
def read_gpu() -> dict:
    exe = os.environ.get("ZHUJUAN_NVIDIA_SMI", "nvidia-smi")
    query = "name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw,power.limit"
    try:
        out = subprocess.run(
            [exe, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if out.returncode != 0:
            return {"available": False, "error": (out.stderr or "").strip()[:200]}
        line = out.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        def num(x):
            try:
                return float(x)
            except ValueError:
                return None
        total, used, free = num(parts[1]), num(parts[2]), num(parts[3])
        return {
            "available": True,
            "name": parts[0],
            "mem_total_mb": total,
            "mem_used_mb": used,
            "mem_free_mb": free,
            "mem_used_pct": round(used / total * 100, 1) if total else None,
            "util_pct": num(parts[4]),
            "temp_c": num(parts[5]),
            "power_w": num(parts[6]),
            "power_limit_w": num(parts[7]),
            "ts": time.time(),
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": str(exc)[:200]}


def gpu_loop() -> None:
    while True:
        gpu = read_gpu()
        with LOCK:
            STATE["gpu"] = gpu
            should_unload = False
            cfg = STATE["auto_unload"]
            running = STATE["running"]
            if cfg.get("enabled") and running and gpu.get("available"):
                free = gpu.get("mem_free_mb") or 0
                if free < float(cfg.get("free_mb_threshold", 700)):
                    if not _GPU_LOW_SINCE[0]:
                        _GPU_LOW_SINCE[0] = time.time()
                    if time.time() - _GPU_LOW_SINCE[0] >= float(cfg.get("sustain_seconds", 15)):
                        should_unload = True
                else:
                    _GPU_LOW_SINCE[0] = 0.0
            else:
                _GPU_LOW_SINCE[0] = 0.0
        if should_unload:
            _GPU_LOW_SINCE[0] = 0.0
            stop_running("auto_unload: 显存不足，自动卸载")
        time.sleep(2)


# ---------------------------------------------------------------- 进程管理
def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _log_path(name: str) -> Path:
    d = ROOT / "data" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.log"


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except Exception:  # noqa: BLE001
        return False


def _wait_http(url: str, seconds: float, proc: subprocess.Popen | None = None) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if _http_ok(url):
            return True
        time.sleep(1)
    return False


def stop_running(reason: str = "user") -> dict:
    with LOCK:
        running = STATE["running"]
        STATE["running"] = None
    if not running:
        return {"stopped": False, "reason": "nothing running"}
    pid = running.get("pid")
    try:
        if running.get("engine") == "llama":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10,
                           creationflags=_no_window())
        elif running.get("engine") == "strata":
            # Strata 由 strata serve 前台进程持有；结束进程树
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10,
                           creationflags=_no_window())
    except Exception as exc:  # noqa: BLE001
        return {"stopped": False, "error": str(exc)}
    with LOCK:
        STATE["last_stop"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason,
                              "model": running.get("model"), "engine": running.get("engine")}
    return {"stopped": True, "model": running.get("model")}


def start_llama(model_key: str, ctx: int, gpu_layers: int = 99, with_mmproj: bool = True) -> dict:
    spec = LLAMA_MODELS.get(model_key)
    if not spec:
        return {"ok": False, "error": f"未知 llama 模型：{model_key}"}
    model_path: Path = spec["model"]
    if not model_path.is_file():
        return {"ok": False, "error": f"模型文件不存在：{model_path}"}
    if not LLAMA_SERVER.is_file():
        return {"ok": False, "error": f"找不到 llama-server：{LLAMA_SERVER}"}
    ctx = int(ctx)
    if ctx < 4096 or ctx > 131072:
        return {"ok": False, "error": "llama.cpp 上下文需在 4096–131072 之间"}
    args = [
        str(LLAMA_SERVER), "-m", str(model_path),
        "--host", "127.0.0.1", "--port", str(LLAMA_PORT),
        "--alias", spec["alias"], "-c", str(ctx), "-ngl", str(int(gpu_layers)),
        "-t", str(max(4, (os.cpu_count() or 8) - 4)), "--jinja", "--flash-attn", "on",
        "--reasoning-budget", "0", "--no-webui", "--metrics",
    ]
    mmproj: Path | None = spec.get("mmproj")
    if with_mmproj and mmproj and mmproj.is_file():
        args += ["-mm", str(mmproj), "--mmproj-offload"]
    log = _log_path("llama-server")
    log_f = open(log, "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(args, stdout=log_f, stderr=subprocess.STDOUT, cwd=str(LLAMA_DIR),
                            creationflags=_no_window())
    ready = _wait_http(f"http://127.0.0.1:{LLAMA_PORT}/health", 180, proc)
    if not ready:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        tail = ""
        try:
            tail = log.read_text(encoding="utf-8", errors="replace")[-600:]
        except OSError:
            pass
        return {"ok": False, "error": "llama-server 启动超时或退出", "log_tail": tail}
    running = {"engine": "llama", "model": model_key, "pid": proc.pid, "port": LLAMA_PORT,
               "ctx": ctx, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "api_key": "", "log": str(log)}
    with LOCK:
        STATE["running"] = running
    return {"ok": True, "running": running}


def start_strata(ctx: int) -> dict:
    profile = STRATA_PROFILES.get(int(ctx))
    if not profile:
        return {"ok": False, "error": "Strata 上下文只支持 16384 / 131072 / 262144"}
    if not STRATA_CMD.is_file():
        return {"ok": False, "error": f"找不到 strata：{STRATA_CMD}"}
    profile_json = STRATA_PROFILE_DIR / f"{profile}.json"
    if not profile_json.is_file():
        return {"ok": False, "error": f"找不到 Strata 配置：{profile_json}"}
    try:
        cfg = json.loads(profile_json.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"ok": False, "error": f"读取 Strata 配置失败：{exc}"}
    port = int(cfg.get("port", 47832))
    api_key = cfg.get("api_key", "")
    log = _log_path("strata-serve")
    log_f = open(log, "w", encoding="utf-8", errors="replace")
    # Strata 的 --profile 接受已保存的预设名（launch-compact-16k / 128k / 256k）
    preset = f"launch-{profile}"
    proc = subprocess.Popen(
        [str(STRATA_CMD), "serve", "--profile", preset, "--host", "127.0.0.1", "--port", str(port)],
        stdout=log_f, stderr=subprocess.STDOUT, cwd=str(STRATA_CMD.parent),
        creationflags=_no_window(),
    )
    # Strata 加载大模型可能需要几分钟；/v1/models 需要带 config 里的 api_key
    def _strata_ok() -> bool:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models",
                                         headers={"Authorization": f"Bearer {api_key}"} if api_key else {})
            with urllib.request.urlopen(req, timeout=3) as resp:
                return 200 <= resp.status < 500
        except Exception:  # noqa: BLE001
            return False
    ready = False
    deadline = time.time() + 600
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if _strata_ok():
            ready = True
            break
        time.sleep(1)
    if not ready:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        tail = ""
        try:
            tail = log.read_text(encoding="utf-8", errors="replace")[-600:]
        except OSError:
            pass
        return {"ok": False, "error": "Strata 启动超时或退出", "log_tail": tail}
    running = {"engine": "strata", "model": "qwen4-35b-a3b", "pid": proc.pid, "port": port,
               "ctx": int(ctx), "profile": profile, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "api_key": api_key, "log": str(log)}
    with LOCK:
        STATE["running"] = running
    return {"ok": True, "running": running}


def status() -> dict:
    with LOCK:
        running = STATE["running"]
        gpu = STATE["gpu"]
        # 检查进程是否还活着
        if running:
            alive = True
            try:
                out = subprocess.run(["tasklist", "/FI", f"PID eq {running['pid']}", "/NH"], capture_output=True,
                                     text=True, timeout=5, creationflags=_no_window()).stdout
                alive = str(running["pid"]) in out
            except Exception:  # noqa: BLE001
                alive = True
            if not alive:
                STATE["last_stop"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "reason": "process exited",
                                      "model": running.get("model"), "engine": running.get("engine")}
                STATE["running"] = None
                running = None
        return {
            "ok": True,
            "running": (dict(running, api_key="") if running else None),
            "last_stop": STATE["last_stop"],
            "gpu": gpu,
            "auto_unload": STATE["auto_unload"],
            "agent_started_at": STATE["agent_started_at"],
            "llama_dir": str(LLAMA_DIR),
            "models": {k: {"path": str(v["model"]), "exists": v["model"].is_file(),
                           "mmproj_exists": bool(v.get("mmproj") and v["mmproj"].is_file())}
                       for k, v in LLAMA_MODELS.items()},
            "strata": {"cmd": str(STRATA_CMD), "exists": STRATA_CMD.is_file()},
        }


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # 安静一点
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def _proxy(self, method: str, body: bytes | None = None) -> None:
        """把 /v1/* 请求转发给正在运行的引擎（只绑定在 127.0.0.1 的 llama-server / Strata）。"""
        with LOCK:
            running = STATE["running"]
        if not running:
            self._send(503, {"error": "没有正在运行的模型"})
            return
        base = f"http://127.0.0.1:{running['port']}"
        headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
        if running.get("api_key"):
            headers["Authorization"] = f"Bearer {running['api_key']}"
        req = urllib.request.Request(base + self.path, data=body if method == "POST" else None,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:  # noqa: BLE001
            self._send(502, {"error": f"引擎请求失败：{exc}"})

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/status"):
            self._send(200, status())
        elif self.path.startswith("/gpu"):
            gpu = read_gpu()
            with LOCK:
                STATE["gpu"] = gpu
            self._send(200, gpu)
        elif self.path.startswith("/v1/"):
            self._proxy("GET")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path.startswith("/v1/"):
            try:
                n = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(n)
            except ValueError:
                raw = b""
            self._proxy("POST", raw)
            return
        body = self._body()
        if self.path.startswith("/start"):
            engine = body.get("engine") or "llama"
            with LOCK:
                cur = STATE["running"]
            if cur:
                self._send(409, {"ok": False, "error": f"已有模型在运行：{cur.get('model')}，请先卸载"})
                return
            if body.get("auto_unload"):
                with LOCK:
                    STATE["auto_unload"].update(body["auto_unload"])
            if engine == "strata":
                result = start_strata(int(body.get("ctx", 262144)))
            else:
                result = start_llama(body.get("model", "qwen3.5-9b"), int(body.get("ctx", 65536)),
                                     int(body.get("gpu_layers", 99)), bool(body.get("mmproj", True)))
            self._send(200 if result.get("ok") else 500, result)
        elif self.path.startswith("/stop"):
            self._send(200, stop_running(body.get("reason") or "user"))
        elif self.path.startswith("/auto-unload"):
            with LOCK:
                STATE["auto_unload"].update(body or {})
            self._send(200, {"ok": True, "auto_unload": STATE["auto_unload"]})
        else:
            self._send(404, {"error": "not found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="烛卷宿主代理")
    parser.add_argument("--host", default=os.environ.get("ZHUJUAN_AGENT_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ZHUJUAN_AGENT_PORT", "8765")))
    args = parser.parse_args()
    threading.Thread(target=gpu_loop, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"zhujuan host agent on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
