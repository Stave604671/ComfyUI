# 启动 nginx：托管 web/dist 静态页面并反代 /api 到 127.0.0.1:8000（监听 8080）
# 用法：powershell -ExecutionPolicy Bypass -File scripts\start-nginx.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$conf = Join-Path $root "deploy\nginx.conf"
$prefix = Join-Path $root "deploy"

$nginx = (Get-Command nginx.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $nginx) {
    $cand = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\nginxinc.nginx_*\nginx-*\nginx.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cand) { $nginx = $cand.FullName }
}
if (-not $nginx) { Write-Host "未找到 nginx，请先 winget install nginxinc.nginx" -ForegroundColor Red; exit 1 }

# nginx 需要 logs / temp 目录存在
foreach ($d in @("logs", "temp", "temp\client_body")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $prefix $d) | Out-Null
}

# 让 nginx 的 mime.types 用安装目录里的；写入 UTF-8 无 BOM
$confDir = Split-Path -Parent $nginx
$finalConf = Join-Path $prefix "nginx.runtime.conf"
$text = [IO.File]::ReadAllText($conf, [Text.UTF8Encoding]::new($false)).Replace("include       mime.types;", "include       `"$($confDir -replace '\\','/')/conf/mime.types`";")
[IO.File]::WriteAllText($finalConf, $text, [Text.UTF8Encoding]::new($false))

& $nginx -p ($prefix -replace '\\','/') -c ($finalConf -replace '\\','/') -g "daemon off;"
