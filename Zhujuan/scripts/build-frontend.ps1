# 构建前端到 web/dist
# 用法：powershell -ExecutionPolicy Bypass -File scripts\build-frontend.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "web")
if (-not (Test-Path "node_modules")) { npm.cmd install }
npm.cmd run build
Write-Host "构建完成：$root\web\dist"
