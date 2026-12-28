# 启动宿主机代理：管理 llama.cpp / Strata 的启动、卸载，并提供 nvidia-smi 实时状态
# 用法：powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1
param(
    [string]$Python = "C:\Users\Administrator\miniconda3\envs\zhujuan\python.exe",
    [int]$Port = 8765
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
& $Python (Join-Path $root "scripts\host_agent.py") --host 0.0.0.0 --port $Port
