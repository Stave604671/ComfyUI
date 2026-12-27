# 技术选型与开发计划 v0.3（定稿候选）

> 2026-12-28 · 在 `dev-plan-v0.2.md` 基础上补全技术栈与本地模型选型，未定项用「假设」标注。

## 1. 名字候选（山海经 / 古典神话向）

| 候选 | 出处 | 气质 | 英文/目录 |
|---|---|---|---|
| **烛卷**（推荐） | 《山海经·大荒北经》烛龙：「其瞑乃晦，其视乃明」——睁眼为昼、闭眼为夜；卷=书卷/世界线 | 开天辟地、执掌明暗；「烛照千卷」 | Zhujuan / `zhujuan` |
| 琅嬛 | 《琅嬛记》天帝藏书之所「琅嬛福地」 | 藏书纳卷，文气重 | Langhuan |
| 开明 | 《山海经·海内西经》开明兽守昆仑九门 | 开启明达，气度大 | Kaiming |
| 大荒 | 《山海经·大荒经》 | 洪荒史诗感 | Dahuang |
| 星槎 | 《博物志》乘槎直上银河 | 穿梭世界线/星河 | Xingcha |

推荐 **烛卷**：既有「创世/昼夜（日粒度演化）」又有「卷（小说/成片）」，不撞 HSR 梗。

---

## 2. 总体技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 前端 | **Svelte 5（runes）+ Vite + TypeScript** | 轻、编译期优化；组件自建为主 |
| 样式 | **Tailwind CSS 4**（Vite 插件） | 原子类、体积小；支持深/浅色 |
| 编辑器 | 普通 textarea 起步；长篇编辑按需引入 **CodeMirror 6**（路由懒加载） | 不引 Monaco |
| 图标 | lucide-svelte | 按需打包 |
| 图谱 | 原生 SVG + 自写力导向布局（不引重型图库） | 节点 < 100 够用 |
| PWA | vite-plugin-pwa | 可安装到桌面、离线壳 |
| 后端 | **Python 3.12 + FastAPI + Uvicorn** | 异步、轻 |
| 校验 | Pydantic v2 | 请求/模型输出 schema 共用 |
| 数据库 | **SQLite（WAL）+ FTS5**，单文件 `data/app.db` | 零运维；迁移脚本管版本 |
| 数据访问 | 标准库 `sqlite3` + 薄 DAO 层 | 少依赖 |
| 实时进度 | **SSE**（`text/event-stream`） | 任务进度/模型状态推送 |
| 任务队列 | 进程内 `asyncio.Queue` + SQLite `jobs` 表（重启可恢复） | 不引 Redis/Celery |
| HTTP 客户端 | httpx | 调本地模型/FreeVideo |
| 鉴权 | 局域网口令（PBKDF2 哈希）+ HttpOnly 会话 cookie | 单用户足够；预留多用户字段 |
| 启动 | `start.ps1`：构建前端产物 + 启动 uvicorn 0.0.0.0:8000 | FreeVideo 默认 8188，不冲突 |
| 日志 | 标准 logging，滚动文件 `data/logs/app.log` | 每个 AI 调用记录请求/响应摘要 |

**新时代基础功能清单**：响应式（手机/平板可写）、PWA 可安装、深浅色、命令面板（Ctrl+K）、快捷键、SSE 实时进度、自动保存、拖拽排序大纲、全文搜索、导入/导出、系统托盘/后台启动（后续可加）。

**许可证注意**：以上全部为 MIT/Apache/BSD 类许可，可闭源商用。

---

## 3. 本地模型选型

> 硬件：RTX 5060 Ti 16GB + 32GB RAM + 16 线程。原则：**文本与视频串行**，同一时刻只占一次显存；模型可随时切换。

### 3.1 文本推理引擎

| 选项 | 推荐度 | 说明 |
|---|---|---|
| **llama.cpp `llama-server`**（GGUF） | ★推荐 | 单二进制、OpenAI 兼容 `/v1/chat/completions`、支持 `response_format: json_schema`（结构化输出稳定）、可精确指定上下文/显存层数、进程退出即释放显存，便于让路给 FreeVideo |
| Ollama | 备选 | 管理方便，同样 OpenAI 兼容；对显存与让路的控制稍粗 |
| vLLM / SGLang | 暂不用 | 面向高并发，16GB 卡 + 单用户过重 |

接入层统一 **OpenAI 兼容接口**，配置文件里写 `base_url/model/api_key`，后续换引擎或云端只改配置。

### 3.2 文本模型

| 角色 | 模型 | 量化/上下文 | 显存估算 | 说明 |
|---|---|---|---|---|
| **日常推演/写作主模型** | **Qwen3.5-9B**（你已实测合适） | Q5_K_M 或 Q6_K；16k–32k 上下文 | ~6.5–8GB + KV 1–3GB | 中文强、指令跟随好；建议关闭/降低思考链，低温 + JSON Schema |
| 备选/高质量复盘 | Qwen3-14B 或同级 14B | Q4_K_M，8k 上下文 | ~9GB + KV ~1.5GB | 用于大纲、关键章节、评审判官；速度慢，单次调用 |
| 轻量兜底 | 同门 4B 级 | Q5/Q8 | 3–5GB | 只在显存紧张时用 |

约定：
- 5 条候选顺序试演，模型只加载一次、连续调用；
- 单次输出全部走 JSON Schema + 解析失败自动重试 1–2 次；
- 上下文采用「相关人物卡 + 最近章节摘要 + 当前大纲 + 检索到的历史片段」，不整本塞入；
- 本地模型路径与云端 profile 并存：设置页可选「本地 / 云端」，默认本地。

### 3.3 其他可选模型（按阶段启用）

| 用途 | 推荐 | 许可 | 何时用 |
|---|---|---|---|
| 图像理解（读参考图/分镜校验） | Qwen3-VL-4B-Instruct | Apache-2.0 | P3 可选（FreeVideo 的本地 VLM 同款） |
| 向量检索（Embedding） | Qwen3-Embedding-0.6B 或 bge-small-zh | Apache-2.0 / MIT | P2 之后按需，初期 SQLite FTS5 足够 |
| 人物定妆/场景图生成 | Qwen-Image（初代，Apache-2.0）或 FLUX.1-schnell（Apache-2.0） | Apache-2.0 | P3；**避开 FreeVideo 里的 Qwen-Image-2.1（研究许可，非商用）** |
| 配音 TTS | CosyVoice / Fun-CosyVoice3 | Apache-2.0 | P4 之后可选，demo 不做 |
| 视频生成 | **FreeVideo 独立版 + VDN（H3 Edge）int8 · Light** | 代码 Apache-2.0；权重 MiniMax H3 社区许可（方案 A） | P4 |

---

## 4. 目录结构（预备）

```
D:\comfyui\Scepter\
  app\                 # FastAPI 后端
    main.py
    api\               # 路由：projects/chapters/outline/entities/... 
    core\              # 配置、鉴权、日志、SSE
    db\                # 连接、迁移、DAO
    services\          # 业务：novel、outline、graph、evolve、asset、render
    adapters\          # llm.py（OpenAI兼容）、freevideo.py
    prompts\           # 提示词模板（可热改）
  web\                 # Svelte 5 + Vite + TS
    src\routes\        # 创作台/图谱台/演化台/片场/设置
    src\lib\           # 组件、store、api client
  data\                # app.db、novels/、assets/、renders/、logs/、backups/
  scripts\             # start.ps1、backup.ps1
  design\              # 设计文档
```

---

## 5. 对开发计划的修订（在 v0.2 基础上）

| 阶段 | 修订点 |
|---|---|
| P0 | 增加 PWA 壳、命令面板骨架、SSE 骨架；端口 8000 |
| P1 | 编辑器先用 textarea + Markdown 预览，CodeMirror 6 作为懒加载增强；备份脚本 |
| P2.1 | 模型设置页明确「本地 llama.cpp / Ollama / 云端」三种连接模板 + 启用 `json_schema`；「调起模型」= 启动 llama-server（或配置的本地服务），进程级卸载让路 |
| P2.2 | 抽取默认用主模型；可切 14B 做一次质量校验 |
| P2.3 | 评分判官可与生成模型同模型分角色提示词，也可切 14B；单次调用全落 `experience` |
| P3 | 定妆/场景图生成选项标注许可：Qwen-Image/FLUX.1-schnell（Apache-2.0）；也可用 H3 Image（同社区许可） |
| P4 | FreeVideo 默认 Light；设置里可选 Medium；渲染前自动停文本服务 |

---

## 6. 开工前最后确认（不阻塞现有结论）

1. **名字**：选「烛卷」还是其它？（定了改名目录）
2. **文本引擎默认**：llama.cpp `llama-server`（推荐）还是 Ollama？
3. **模型文件位置**：默认放 `D:\comfyui\Scepter\models\` 还是你另有目录？（现在不下载，只定路径）
4. **界面语言**：先中文单语；是否预留 i18n？（建议预留结构，先只做中文）
5. **编辑器**：起步用纯 textarea + Markdown 预览够不够，还是 M1 直接上 CodeMirror 6？

以上默认取值：烛卷 / llama.cpp / `D:\comfyui\Scepter\models\` / 中文（预留 i18n 结构）/ textarea 起步 + 懒加载 CodeMirror。
