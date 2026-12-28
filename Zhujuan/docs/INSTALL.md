# 烛卷 · 安装与部署手册（Windows）

> 适用于把系统装在**台式机或笔记本**上；所有数据在 `data/` 目录，整目录拷走即可迁移。

## 0. 环境组成

| 组件 | 版本 | 用途 |
|---|---|---|
| Git for Windows | 2.56+ | 拉代码 |
| Miniconda | 26.x | 创建 Python 环境 |
| Python | 3.12（conda 环境 `zhujuan`） | 后端运行时 |
| uv | 0.14+ | 安装/管理后端依赖 |
| Node.js LTS | 26.x | 构建前端 `web/dist` |
| nginx | 1.31+ | 托管前端静态文件 + 反代 `/api` |
| llama.cpp `llama-server` (CUDA 13.5) | b13735+ | 本地文本模型（`D:\zhujuan\llama\bin`） |
| （后续）FreeVideo 独立版 0.7.x | — | 本地视频生成（P4） |
| （可选）Unsloth Desktop | 2026-12-17+ | 本地微调模型（P5，见 DEVPLAN） |

## 1. 首次安装（新机器）

```powershell
# 1) 基础工具（winget）
winget install --id Git.Git -e
winget install --id Anaconda.Miniconda3 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id nginxinc.nginx -e
winget install --id astral-sh.uv -e

# 2) 重开终端，让 PATH 生效
# 3) 创建 Python 3.12 环境
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/main
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/r
conda tos accept --override-channels --channel https://repo.anaconda.com/pkgs/msys2
conda create -n zhujuan python=3.12 -y

# 4) 获取代码
cd D:\comfyui
git clone <你的仓库> # 或在已有目录切换分支：git checkout zhujuan
cd Zhujuan

# 5) 后端依赖（uv）
uv pip install --python C:\Users\<用户>\miniconda3\envs\zhujuan\python.exe -r pyproject.toml

# 6) 前端依赖与构建
cd web
npm install
npm run build      # 产出 web\dist
cd ..
```

> nginx 用 winget 安装后，`scripts\start-nginx.ps1` 会自动定位其安装目录并生成 `deploy\nginx.runtime.conf`。

## 1.5 Docker 方式（推荐，便于迁移 / 自由组合算力）

前置：Docker Desktop（Windows，WSL2 后端）。

目录约定（宿主机用 D 盘独立目录，与源码分离）：

```
D:\zhujuan\
  data\        # SQLite app.db（挂到容器 /data）
  backups\     # 自动备份（挂到容器 /data/backups）
  models\      # 后续 GGUF 模型（挂到容器 /models）
  logs\
```

启动（在 `Zhujuan\` 目录）：

```powershell
# 首次或改了代码
docker compose up -d --build
# 日常
docker compose up -d
docker compose ps
docker compose logs -f backend
docker compose down          # 停止（数据保留在 D:\zhujuan）
```

- 前端页面：`http://127.0.0.1:8080`（nginx 静态托管 `web\dist` + 反代 `/api` 到 backend 容器）
- **局域网访问**：容器已把 8080/8000 绑定到 `0.0.0.0`，其他设备（手机/平板/另一台电脑）直接访问 `http://<本机局域网IP>:8080`（`ipconfig` 查看，如 `192.168.1.14`）。若系统防火墙开启，需放行入站 TCP 8080（管理员 PowerShell：`New-NetFirewallRule -DisplayName "Zhujuan 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow`）。手机浏览器会自动适配：侧栏变为抽屉（左上角 ☰ 打开/点击章节自动收起），编辑区和按钮加大，符合移动端触控。
- 端口可改：环境变量 `ZHUJUAN_PORT`（默认 8080）、`ZHUJUAN_BACKEND_PORT`（默认 8000）
- 前端改了代码要在宿主机重新 `cd web; npm run build`，`web\dist` 是只读挂载进 nginx 的，无需重建镜像
- 后端改了 `app\` 代码：`docker compose up -d --build backend`
- 数据迁移（两种都行）：
  1. **整目录拷**：把 `D:\zhujuan\` 整个拷到新机器，改 `docker-compose.yml` 里的挂载路径后 `docker compose up -d`。
  2. **SQL 包迁移（推荐，前端可点）**：
     - 旧环境：设置页 → 「立即备份」/「导出 SQL 包」，会生成 `schema.sql` + `tables/*.sql` + `all.sql` 的 zip（`/api/backup/export-sql` 或某次备份的「下载 SQL」）。
     - 新环境：二选一
       - 启动后到设置页 → 「导入 SQL 包」上传 zip（导入前会自动备份当前库）；
       - 或把 zip 放进 `D:\zhujuan\import\`（或解压出 `schema.sql`+`tables/` 放进去），`docker compose up -d`。容器里已设置 `ZHUJUAN_IMPORT_SQL=/import`，库为空时会自动导入；库已有数据则跳过（不会覆盖）。
     - 也可以直接跑：`docker run --rm -v D:/zhujuan/import:/import:ro -e ZHUJUAN_IMPORT_SQL=/import zhujuan-backend:local ...`（启动时自动执行，无需手工命令）。
- 笔记本容器 + 台式机算力：后端/nginx 可跑在笔记本容器里，模型与 FreeVideo 走台式机的 HTTP 地址（后续在设置页配置）

## 2. 启动（不用 Docker 的本机方式）

```powershell
# 终端 A：后端（0.0.0.0:8000，局域网可访问）
powershell -ExecutionPolicy Bypass -File scripts\start-backend.ps1

# 终端 B：nginx（0.0.0.0:8080，托管 dist + 反代 /api）
powershell -ExecutionPolicy Bypass -File scripts\start-nginx.ps1
```

- 本机访问：`http://127.0.0.1:8080`
- 局域网其他设备：`http://<本机局域网IP>:8080`（`ipconfig` 查看；首次需放行 Windows 防火墙 8080 入站）
- 开发模式（改前端实时刷新）：`cd web; npm run dev` → `http://<IP>:5173`，`/api` 自动代理到 8000

## 2.5 llama.cpp（CUDA）与宿主代理

后端容器不直接碰显卡和进程：模型启停、显存监控由宿主机上的 `scripts\host_agent.py` 代管，后端通过 `ZHUJUAN_AGENT_URL`（默认 `http://host.docker.internal:8765`）访问它。

```powershell
# 1) 下载 llama.cpp CUDA 发行版（GitHub；黑白名单用 -4 走 IPv4 更稳）
New-Item -ItemType Directory -Force D:\zhujuan\llama | Out-Null
curl.exe -4 -L -o D:\zhujuan\llama\llama-cuda.zip "https://github.com/ggml-org/llama.cpp/releases/download/b13735/llama-b13735-bin-win-cuda-13.5-x64.zip"
curl.exe -4 -L -o D:\zhujuan\llama\cudart.zip "https://github.com/ggml-org/llama.cpp/releases/download/b13735/cudart-llama-bin-win-cuda-13.5-x64.zip"
Expand-Archive D:\zhujuan\llama\llama-cuda.zip -DestinationPath D:\zhujuan\llama\bin -Force
Expand-Archive D:\zhujuan\llama\cudart.zip -DestinationPath D:\zhujuan\llama\bin -Force

# 2) 启动宿主代理（保持这个窗口/进程开着）
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1
```

- 打开网页 → **设置 → 文本模型**：可看到 GPU 实时显存/利用率曲线（每 2 秒），可点「启动 / 卸载模型」。
- 默认 `Qwen3.5-9B`（llama.cpp CUDA）：上下文在 4096–131072 之间任意填，8G 显存也能开 64K（默认 64K），16G 更宽裕。
- 上下文调小 / 显存吃紧：默认「空闲显存 < 700MB 持续 15 秒」时宿主代理会自动卸载模型；阈值和时长可在设置页改（也可关掉）。
- `Qwen3.8-27B` 权重未下载，前端置灰不可选。
- `Qwen4-35B-A3B` 走本机 Strata 引擎（`D:\Strata`，模型 `D:\Strata\models\qwen4-35b-a3b`），默认 256K 上下文，另有 16K/128K 可选；体积大、可能吃满 CPU，按需手动启动。
- 「工具模式」默认开启：后端调模型前会按当前上下文的 70% 做 harness 式压缩（把较早对话压成一条「前情摘要」，保留 system 与最近 6 条），避免越界报错。
- 宿主代理也可直接调试：`GET http://127.0.0.1:8765/status`、`/gpu`；`POST /start`、`/stop`、`/auto-unload`。

## 3. 端口与目录

| 项 | 值 |
|---|---|
| nginx | 8080 |
| 后端 API | 8000（仅本机） |
| SQLite | `data\app.db`（WAL 模式） |
| 自动备份 | `data\backups\backup-YYYYMMDD-HHMMSS\`（app.db + core.json + manifest.json） |
| 日志 | `data\logs\` |
| 模型目录 | `D:\zhujuan\models\`（容器内 `/models`）：`Qwen3.5-9B-Q5_K_M.gguf`（主模型 6.13GB）、`mmproj-F16.gguf`（多模态投影 0.86GB） |

### 模型下载（ModelScope，unsloth/Qwen3.5-9B-GGUF）

```powershell
curl.exe -L -C - -o D:\zhujuan\models\Qwen3.5-9B-Q5_K_M.gguf "https://modelscope.cn/models/unsloth/Qwen3.5-9B-GGUF/resolve/master/Qwen3.5-9B-Q5_K_M.gguf"
curl.exe -L -C - -o D:\zhujuan\models\mmproj-F16.gguf "https://modelscope.cn/models/unsloth/Qwen3.5-9B-GGUF/resolve/master/mmproj-F16.gguf"
```

其他可选量化：Q4_K_M（5.29GB，更省显存）、Q6_K（6.95GB，更高质量）、Q8_0（8.87GB）；mmproj 用于图文/视频理解输入。

## 4. 迁移到另一台电脑（台式机 ↔ 笔记本）

1. 新机器按第 1 节装好环境（Git / Miniconda / Node / nginx / uv）并创建 `zhujuan` 环境、装好依赖、构建 `web\dist`。
2. 拷贝整个 `Zhujuan\` 目录（必须包含 `data\`；`models\`、渲染产物较大可按需拷）。
3. 修改 `deploy\nginx.conf` 里的两处路径 `D:/comfyui/Zhujuan/...` 为新路径。
4. 启动后端 + nginx 即可，数据原样可用。
5. 备份恢复：设置页 → 选择一个备份 → 恢复（恢复前会自动备份当前状态）。

## 5. 常见问题

- **npm 被 PowerShell 禁止运行脚本**：用 `npm.cmd`，或 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。
- **conda 提示 Terms of Service**：执行第 1 节的 `conda tos accept` 三条命令。
- **8080 被占用**：改 `deploy\nginx.conf` 的 `listen`。
- **端口不通**：检查 `start-backend.ps1` 是否用 `--host 0.0.0.0`，以及防火墙。
- **旧版 Python 窗口残留**：用 `Get-Process python | Stop-Process` 后重启。
