# 启动烛卷后端（FastAPI + Uvicorn），默认监听 0.0.0.0:8000
# 用法：powershell -ExecutionPolicy Bypass -File scripts\start-backend.ps1
param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8000,
    [string]$Python = "C:\Users\Administrator\miniconda3\envs\zhujuan\python.exe"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path $Python)) {
    Write-Host "找不到 Python 环境：$Python" -ForegroundColor Red
    Write-Host "请先按 docs\INSTALL.md 创建 conda 环境 zhujuan，或用 -Python 指定解释器。"
    exit 1
}
# 如依赖缺失，用 uv 补装（首次或迁移后）
& $Python -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "安装后端依赖（uv）..."
    uv pip install --python $Python -r pyproject.toml
}

New-Item -ItemType Directory -Force -Path "$root\data\logs" | Out-Null
& $Python -m uvicorn app.main:app --host $BindHost --port $Port
