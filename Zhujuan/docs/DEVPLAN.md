# 烛卷 · 开发计划（开工版 v0.5）

> 2026-12-28 · 命名「烛卷」；分支 `zhujuan`；本地引擎 llama.cpp。

## 阶段总览

| 阶段 | 内容 | 状态 |
|---|---|---|
| **M0 地基** | 仓库分支、后端 FastAPI+SQLite、前端 Svelte5+Vite+TS、nginx 部署、自动备份、文档 | **基本完成（本日）** |
| **M1 小说创作** | 项目/卷/章、自动保存+历史版本、大纲、设定卡（人物/地点/道具/势力）+关系+事件、搜索、备份恢复 | **已随 M0 一起跑通，待你验收** |
| **M2.1 接模型** | 模型设置页（3 档可选）、llama.cpp/Strata 启动停止、单步推演、回写与复盘 | **已交付模型管理 + 健康测试（`POST /api/model/health`）；单步推演/回写待做** |
| **M2.2 图谱抽取** | 从正文抽人物/关系/事件，逐条确认 | 未开始（快速生成里的「故事 → 设定卡/关系」已先行验证链路） |
| **M2.3 演化引擎** | 日循环、火种值、主角色线、5 候选顺序试演、干预/回滚 | 未开始 |
| **M3 锁稿预制作** | 锁稿快照、人物定妆/场景/道具审批流、分镜卡 | 未开始 |
| **M4 视频生成** | FreeVideo 适配、单镜头/批量渲染、预览导出 | **已交付 FreeVideo 适配（宿主代理 `/freevideo/*`）、设置页载入/卸显存/停止 + demo 测试、快速生成（批量分镜+合成+存为作品）；多世界线出片待 M2/M3** |
| **M5 经验与调教** | 经验库/偏好权重；Unsloth 本地微调（见下） | 未开始 |

## M0/M1 已交付

- `app/`：`config.py` `db.py` `backup.py` `routers/{system,books,settings}.py`
- `web/`：Svelte 5 + TS + Vite，视图 `NovelView`（完整）/`GraphView`（设定卡+关系+事件）/`EvolveView`/`StudioView`（占位）/`SettingsView`（模型三档切换 + 备份）
- `deploy/nginx.conf` + `scripts/{start-backend,start-nginx,build-frontend}.ps1`
- Docker：`docker-compose.yml`（backend + nginx）、`docker/backend.Dockerfile`、`docker/nginx.Dockerfile`、`docker/nginx.docker.conf`；宿主机数据目录 `D:\zhujuan\{data,backups,models,logs}` 挂载进容器（`/data`、`/models`）；端口 8080→nginx、8000→backend（可用 `ZHUJUAN_PORT`/`ZHUJUAN_BACKEND_PORT` 覆盖）；本机非 Docker 启动方式保留作备选
- 自动备份：保存后记账 → 到期自动/手动/恢复前备份；一次备份含 `app.db`（VACUUM INTO）、`core.json`、`settings.json`、`manifest.json`（SHA-256）、`sql/`（`schema.sql` + `tables/*.sql` + `all.sql`）
- SQL 迁移：`app/sql_dump.py`（导出/导入/zip）；接口 `POST /api/backup/export-sql`、`POST /api/backup/{name}/sql-zip`、`GET /api/backup/sql-zip/{name}`、`POST /api/backup/import-sql`；启动自动导入环境变量 `ZHUJUAN_IMPORT_SQL`（容器默认 `/import`，挂载 `D:/zhujuan/import`；库空才导）

## M2.1 模型接入设计（3 档，前端主动选择）

| 档位 | 模型 | 引擎 | 上下文 | 显存 | 用途 |
|---|---|---|---|---|---|
| `qwen3.5-9b`（默认） | Qwen3.5-9B Q5_K_M（6.13GB）+ mmproj-F16（多模态，0.86GB） | llama.cpp CUDA | 默认 65536，可自由调 4096–131072 | 64K ctx 实测约 9GB | 日常推演、5 候选、抽取；已下载到 `D:\zhujuan\models\` |
| `qwen3.8-27b`（置灰） | Qwen3.8-27B Q3_K_M/IQ4_XS | llama.cpp CUDA | 8192 | ~12–14GB | 权重暂未下载，前端置灰；后续作高质量大纲/复盘/判官 |
| `qwen4-35b-a3b`（按需） | Qwen4-35B-A3B 本地量化 | **Strata**（`D:\Strata`） | 默认 262144（256K），可选 16K/128K | 16K 实测约 14GB | 长上下文实验档；可能吃满 CPU |
| 无审查（可选扩展） | Qwen3.5-9B-abliterated | llama.cpp CUDA | 16384 | ~8GB | 黑暗/冲突剧情少被拒 |

- 已实现：设置页切换默认档位与上下文长度（`PUT /api/settings/model-profiles/active`、`PUT /api/settings/model-options`）；调用层统一 OpenAI 兼容 `/v1/chat/completions`。
- 已实现：宿主代理 `scripts/host_agent.py`（`scripts/start-agent.ps1` 启动）代管 llama-server / strata serve 的启停，`/api/model/{status,start,stop,gpu,chat}` 转接；设置页显示 nvidia-smi 实时显存/利用率曲线，可一键「启动 / 卸载模型」。
- 自动卸载：空闲显存低于阈值（默认 700MB）持续 N 秒（默认 15s）时宿主代理自动停掉运行中的模型；阈值可调、可关。
- 工具模式默认开启：`app/inference.py` 在每次调用前按当前上下文的 70% 做 harness 式压缩（较早对话 → 前情摘要，保留 system 与最近 6 条），避免越界。
- GPU 调度器：单通道队列，文本/嵌入/视频串行（`app/video_runner.py` 的 `GPU_LOCK` + `ensure_video_ready` 已落地）。
- 健康测试：设置页每个模型卡「载入并测试」→ `POST /api/model/health`（`model_manager.health`：`ensure_text` 必要时启动/切换 → 短提示测延迟与回复）。
- FreeVideo 接入：`app/freevideo.py`（经宿主代理 `/freevideo/*`）、`app/video_runner.py`（锁、停文本、确保视频就绪、提交/轮询/取消任务、结果提取）、`app/routers/video.py`（状态/启停/释放/demo/文件流）、`app/quick.py` + `app/routers/quick.py`（故事 → 严格 JSON 计划 → 批量 generate+assemble → 存档为作品）；DB `schema_version=2` 新增 `quick_runs`（同步 SQL 导出与核心备份表白名单）；前端新增 `QuickView.svelte`、设置页视频模型与 demo 区、`api.ts` 类型与样式。
- 版权/合规：方案 A，FreeVideo 独立版 Apache-2.0 + MiniMax H3，避开 Bandit/Qwen-Image-2.1 等非商用组件；视频参数 `light`。

## 向量模型调研结果（补充）

- 微信视觉团队 **WeMM-Embedding**（VL：2B/4B/9B，2026-08-25；**WeMM-Embedding-Omni**：0.9B/3B/5B/9B/35B-A3B，2026-12-08）——官方自述 MMEB 多模态榜超 Qwen3-VL-Embedding，但**代码 Apache-2.0 而权重是 `wemm-model-license`（自定义协议）**，商用前需核实条款；文本检索原生强项在图文/音视频，纯文本仍以 Qwen3-Embedding/BGE 为稳妥。
- **结论**：向量检索**按你说的优先 Qwen3-Embedding-4B（Apache-2.0）**，BGE-M3 作中文混合检索备选；WeMM 暂列观察。

## M5 · 用 Unsloth 调教本地模型（纳入行程）

背景：Unsloth 在 **2026-12-17** 发布 **Unsloth Desktop**（开源免费，Windows/macOS/Linux；本地运行 + 训练，支持 Qwen4、Qwen3.8、Gemma 等，带 OpenAI 兼容 API），且 12 月 10 日发布「Train your own GGUF」流程。

计划：
1. **数据积累（M2 起自动做）**：经验库记录每章正文、推演候选、你选的线、你的修改态度（接受/拒绝/改写）。这是将来微调的金矿。
2. **M5.1 导出训练集**：`data/training/` 生成 jsonl（指令=设定+上下文，回复=你最终采纳/亲手写的正文），按作品/风格分组。
3. **M5.2 小规模 LoRA 实验**：Unsloth Desktop 训练 Qwen3.5-9B 的 LoRA（16GB 显存需 QLoRA 4-bit），只做「文风/叙事习惯」适配，不学设定事实（事实靠 RAG/图谱）。
4. **M5.3 评估与上线**：用同一批题对比基座 vs LoRA 的胜率（由你人工抽评），达标才在设置里作为第四档「我的调教版」加载。
5. 许可提醒：Apache-2.0 基座允许；微调产物自用/商用注意上游条款；不训练/不蒸馏 H3 输出（方案 A 已约定）。
