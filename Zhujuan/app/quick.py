"""快速生成：故事 → 文本模型出设定卡/关系/分镜 → FreeVideo 批量出片 → 可存为作品。"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime

from . import config, db, freevideo, inference, model_manager, video_runner
from .freevideo import VideoError

QUICK_LOCK = threading.Lock()
QUICK_RUNNING: set[str] = set()
QUICK_CANCEL: set[str] = set()
SAVE_LOCK = threading.Lock()

ENTITY_KINDS = ("character", "place", "item", "faction")
KIND_ALIASES = {
    "character": "character", "人物": "character", "角色": "character", "char": "character", "person": "character",
    "place": "place", "地点": "place", "场景": "place", "location": "place", "scene": "place", "setting": "place",
    "item": "item", "道具": "item", "物品": "item", "object": "item", "prop": "item",
    "faction": "faction", "势力": "faction", "组织": "faction", "团体": "faction", "org": "faction", "group": "faction",
}
CARD_KEYS = ("appearance", "personality", "speech", "goal", "fear", "secret", "bottom")
ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
DEFAULT_SHOT_SECONDS = 3.0


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "；".join(t for t in (_to_text(v) for v in value) if t)
    if isinstance(value, dict):
        return "；".join(f"{k}：{_to_text(v)}" for k, v in value.items() if _to_text(v))
    return str(value).strip()


def _to_seconds(value, fallback: float = DEFAULT_SHOT_SECONDS) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        n = fallback
    if n != n or n <= 0:
        n = fallback
    return round(max(1.625, min(30.0, n)), 3)


def _video_cfg() -> dict:
    return config.load_settings().get("video") or {}


# ---------------------------------------------------------------- 解析与规范化
def parse_json_payload(text: str) -> dict:
    """从模型输出里尽量抠出 JSON 对象：支持 ```json 代码块、前后闲话、尾逗号。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("模型输出为空")
    candidates: list[str] = []
    for m in re.finditer(r"```(?:json|JSON)?\s*(.*?)```", raw, re.S):
        block = m.group(1).strip()
        if block:
            candidates.append(block)
    candidates.append(raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start:end + 1])
    for item in candidates:
        for attempt in (item, re.sub(r",\s*([}\]])", r"\1", item)):
            try:
                data = json.loads(attempt)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    raise ValueError("模型输出不是有效 JSON")


def _norm_kind(value) -> str:
    key = str(value or "").strip().lower()
    return KIND_ALIASES.get(key, "character" if key not in ENTITY_KINDS else key)


def normalize_entities(items) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return out
    for raw in items:
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            continue
        name = _to_text(raw.get("name") or raw.get("title") or raw.get("名称"))
        if not name or name in seen:
            continue
        seen.add(name)
        kind = _norm_kind(raw.get("kind") or raw.get("type"))
        src_card = raw.get("card")
        card: dict[str, str] = {}
        if isinstance(src_card, str):
            card["appearance"] = src_card.strip()
        elif isinstance(src_card, dict):
            for k in CARD_KEYS:
                if k in src_card:
                    card[k] = _to_text(src_card.get(k))
        for k in CARD_KEYS:
            if k not in card and k in raw and k != "card":
                card[k] = _to_text(raw.get(k))
            card.setdefault(k, "")
        # 模型常把描述塞进 description / note
        note = _to_text(raw.get("description") or raw.get("note") or raw.get("desc"))
        if note and not any(card.get(k) for k in CARD_KEYS):
            card["appearance" if kind == "character" else "personality"] = note
        elif note and not card.get("appearance") and kind == "character":
            card["appearance"] = note
        out.append({"name": name[:60], "kind": kind, "card": card})
        if len(out) >= 16:
            break
    return out


def normalize_relations(items, entities: list[dict]) -> list[dict]:
    names = [e["name"] for e in entities]
    by_norm = {re.sub(r"\s+", "", n): n for n in names}
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    if not isinstance(items, list):
        return out
    for raw in items:
        if not isinstance(raw, dict):
            continue
        a = _to_text(raw.get("from") or raw.get("from_name") or raw.get("source") or raw.get("a"))
        b = _to_text(raw.get("to") or raw.get("to_name") or raw.get("target") or raw.get("b"))
        a = a if a in names else by_norm.get(re.sub(r"\s+", "", a), "")
        b = b if b in names else by_norm.get(re.sub(r"\s+", "", b), "")
        if not a or not b or a == b:
            continue
        kind = _to_text(raw.get("kind") or raw.get("type") or raw.get("relation")) or "关系"
        note = _to_text(raw.get("note") or raw.get("description"))
        key = (a, b, kind)
        if key in seen:
            continue
        seen.add(key)
        out.append({"from": a, "to": b, "kind": kind[:30], "note": note[:200]})
        if len(out) >= 40:
            break
    return out


def _fallback_prompt(story: str) -> str:
    clean = re.sub(r"\s+", " ", (story or "").strip())[:500]
    return (
        "integrated_multimodal_description: [Shot 1] Cinematic film still, natural light, rich detail. "
        f"The scene depicts: {clean}.\n\n"
        "overall_soundscape: gentle ambient sounds matching the scene.\n\n"
        "non_diegetic_music: soft instrumental music."
    )


def normalize_shots(items, story: str, requested: int, aspect_default: str) -> list[dict]:
    out: list[dict] = []
    if isinstance(items, list):
        for raw in items:
            if not isinstance(raw, dict):
                continue
            title = _to_text(raw.get("title") or raw.get("name")) or f"镜头{len(out) + 1}"
            prompt = _to_text(raw.get("prompt") or raw.get("description"))
            if not prompt:
                continue
            aspect = str(raw.get("aspect") or "").strip()
            if aspect not in ASPECTS:
                aspect = ""
            out.append({
                "index": len(out) + 1,
                "title": title[:60],
                "prompt": prompt,
                "seconds": _to_seconds(raw.get("seconds"), DEFAULT_SHOT_SECONDS),
                "aspect": aspect or aspect_default,
            })
            if len(out) >= 8:
                break
    if requested and requested > 0:
        out = out[:requested]
    if not out:
        out = [{
            "index": 1,
            "title": "开场镜头",
            "prompt": _fallback_prompt(story),
            "seconds": DEFAULT_SHOT_SECONDS,
            "aspect": aspect_default,
        }]
    return out


def normalize_plan(data: dict, story: str, fallback_title: str, requested_shots: int) -> tuple[dict, list[dict]]:
    vcfg = _video_cfg()
    aspect_default = vcfg.get("aspect") or "16:9"
    if aspect_default not in ASPECTS:
        aspect_default = "16:9"
    title = _to_text(data.get("title")) or fallback_title or "未命名短片"
    entities = normalize_entities(data.get("entities"))
    relations = normalize_relations(data.get("relations"), entities)
    shots = normalize_shots(data.get("shots"), story, requested_shots, aspect_default)
    plan = {"title": title[:80], "synopsis": _to_text(data.get("synopsis"))[:300],
            "entities": entities, "relations": relations}
    return plan, shots


# ---------------------------------------------------------------- 调用文本模型出计划
def _plan_messages(story: str, title: str, shots: int) -> list[dict]:
    system = (
        "你是一位短片导演兼设定策划。根据用户的故事，输出「实体设定卡 + 关系 + 分镜」，只输出一个严格 JSON 对象，"
        "不要输出任何解释、Markdown 或代码块标记以外的文字。\n"
        "JSON 结构：\n"
        "{\n"
        '  "title": "简短中文片名",\n'
        '  "entities": [{"name": "名字", "kind": "character|place|item|faction", "card": '
        '{"appearance": "外貌/外观", "personality": "性格/氛围", "speech": "说话方式", "goal": "目标", '
        '"fear": "恐惧", "secret": "秘密", "bottom": "底线"}}],\n'
        '  "relations": [{"from": "实体A的名字", "to": "实体B的名字", "kind": "关系（如 师徒/敌对/守护）", "note": "简短说明"}],\n'
        '  "shots": [{"index": 1, "title": "镜头中文小标题", "prompt": "英文视频提示词", "seconds": 3, "aspect": "16:9"}]\n'
        "}\n"
        "要求：\n"
        f"1. entities 4–8 个，至少 1 个 character；地点/道具/势力也各自建卡；非人物的 card 用 appearance 或 personality 写描述即可。\n"
        "2. relations 的 from/to 必须与 entities 的 name 完全一致；没有关系就给空数组。\n"
        f"3. shots 恰好 {shots} 个，index 从 1 递增；每个镜头 seconds 取 2–5 秒；aspect 用 \"{_aspect_default()}\" 或 \"9:16\"。\n"
        "4. shots[].prompt 必须是英文 FreeVideo H3 提示词，单个镜头格式：\n"
        "   integrated_multimodal_description: [Shot 1] 以英文写风格、构图、光线、人物动作、环境细节；"
        "若有人物对白，写成 The woman (S1) says: <d>[Chinese] 台词</d>，不要把台词放进普通引号。\n"
        "   （空行）overall_soundscape: 英文环境音描述。\n"
        "   （空行）non_diegetic_music: 英文配乐描述。\n"
        "5. 全部中文内容用中文写，prompt 用英文写；不要编造与故事无关的内容。"
    )
    user = f"故事：\n{story.strip()[:6000]}"
    if title.strip():
        user += f"\n\n期望片名：{title.strip()}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _aspect_default() -> str:
    v = _video_cfg().get("aspect") or "16:9"
    return v if v in ASPECTS else "16:9"


def _choose_text(profile: str | None, context: int | None) -> tuple[str | None, int | None]:
    if profile:
        return profile, context
    settings = config.load_settings()
    active = (settings.get("models") or {}).get("active")
    if context is not None:
        return active, context
    return active, None


def generate_plan(story: str, title: str = "", shots: int | None = None,
                  profile: str | None = None, context: int | None = None) -> tuple[dict, list[dict], dict]:
    """确保文本模型在跑 → 出 JSON 计划（失败重试一次）。返回 (plan, shots, text_info)。"""
    vcfg = _video_cfg()
    wanted = int(shots or vcfg.get("quick_shots") or 3)
    wanted = max(1, min(6, wanted))
    target, ctx = _choose_text(profile, context)
    loaded = model_manager.ensure_text(target, ctx)
    if not loaded.get("ok"):
        raise RuntimeError(loaded.get("error") or "文本模型启动失败")
    messages = _plan_messages(story, title, wanted)
    last_err = ""
    for attempt in range(2):
        payload = messages
        if attempt == 1:
            payload = messages + [{
                "role": "user",
                "content": "上一次输出无法解析为 JSON。请只输出严格 JSON 对象，不要任何其他文字。",
            }]
        result = inference.raw_chat(payload, temperature=0.5, max_tokens=3000, timeout=420)
        text = ((result.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        try:
            data = parse_json_payload(text)
            plan, shot_list = normalize_plan(data, story, title, wanted)
            if not plan["entities"] and not data.get("shots"):
                raise ValueError("JSON 缺少 entities/shots")
            return plan, shot_list, {"model": loaded.get("model"), "started": bool(loaded.get("started"))}
        except ValueError as exc:
            last_err = str(exc)
            if attempt == 0:
                continue
    snippet = (text or "").strip().replace("\n", " ")[:160]
    raise RuntimeError(f"模型输出的计划无法解析（{last_err}）：{snippet}")


# ---------------------------------------------------------------- 数据库读写
def _decode_row(row, detail: bool = True) -> dict:
    def loads(value, fallback):
        if not value:
            return fallback
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    plan = loads(row.get("plan_json"), {}) or {}
    shots = loads(row.get("shots_json"), []) or []
    video = loads(row.get("video_json"), None)
    progress = loads(row.get("progress_json"), {}) or {}
    base = {
        "id": row["id"],
        "title": row["title"],
        "status": row["status"],
        "project_id": row.get("project_id"),
        "error": row.get("error") or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if not detail:
        base.update({
            "story_preview": (row.get("story") or "")[:120],
            "shot_count": len(shots),
            "entity_count": len(plan.get("entities") or []),
            "video": video,
            "stage": progress.get("stage"),
            "fraction": progress.get("fraction"),
        })
        return base
    base.update({
        "story": row.get("story") or "",
        "plan": plan,
        "shots": shots,
        "video": video,
        "progress": progress,
        "log": row.get("log") or "",
    })
    return base


def _get_row(run_id: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM quick_runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None


def _update_run(run_id: str, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = db.now()
    for key in ("plan", "shots", "progress"):
        if key in fields:
            db_key = ("plan_json" if key == "plan" else "shots_json" if key == "shots" else "progress_json")
            value = fields.pop(key)
            fields[db_key] = json.dumps(value if value is not None else ({} if db_key != "shots_json" else []),
                                        ensure_ascii=False)
    if "video" in fields:
        value = fields.pop("video")
        fields["video_json"] = json.dumps(value, ensure_ascii=False) if value else ""
    sets = ", ".join(f"{k}=?" for k in fields)
    try:
        with db.connect() as conn:
            conn.execute(f"UPDATE quick_runs SET {sets} WHERE id=?", (*fields.values(), run_id))
    except Exception:  # noqa: BLE001
        pass


def reconcile_stale() -> None:
    """后端重启后，之前停在 generating 的任务不会再有线程推进，标成错误避免前端一直轮询。"""
    with QUICK_LOCK:
        running = set(QUICK_RUNNING)
    with db.connect() as conn:
        rows = conn.execute("SELECT id FROM quick_runs WHERE status='generating'").fetchall()
        stale = [r["id"] for r in rows if r["id"] not in running]
        for run_id in stale:
            conn.execute(
                "UPDATE quick_runs SET status='error', error=?, updated_at=? WHERE id=? AND status='generating'",
                ("后端重启导致生成中断，可重新点「生成视频」", db.now(), run_id),
            )


def create_run(story: str, title: str, shots: int | None, profile: str | None, context: int | None) -> dict:
    story = (story or "").strip()
    if not story:
        raise ValueError("先写点故事")
    plan, shot_list, info = generate_plan(story, title, shots, profile, context)
    run_id = uuid.uuid4().hex[:12]
    t = db.now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO quick_runs(id, title, story, status, plan_json, shots_json, progress_json, log, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (run_id, plan["title"], story, "planned", json.dumps(plan, ensure_ascii=False),
             json.dumps(shot_list, ensure_ascii=False), "{}", "", t, t),
        )
    run = get_run(run_id)
    run["text_model"] = info
    return run


def list_runs() -> list[dict]:
    reconcile_stale()
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM quick_runs ORDER BY created_at DESC, rowid DESC LIMIT 60").fetchall()
    items = [_decode_row(dict(r), detail=False) for r in rows]
    with QUICK_LOCK:
        for it in items:
            it["running"] = it["id"] in QUICK_RUNNING
    return items


def get_run(run_id: str) -> dict:
    reconcile_stale()
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    run = _decode_row(row, detail=True)
    with QUICK_LOCK:
        run["running"] = run_id in QUICK_RUNNING
    return run


def save_edits(run_id: str, payload: dict) -> dict:
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能改分镜")
    vcfg = _video_cfg()
    aspect_default = vcfg.get("aspect") or "16:9"
    plan = None
    shots = None
    if isinstance(payload.get("plan"), dict):
        raw_plan = payload["plan"]
        title = _to_text(raw_plan.get("title")) or row["title"]
        entities = normalize_entities(raw_plan.get("entities"))
        relations = normalize_relations(raw_plan.get("relations"), entities)
        plan = {"title": title[:80], "synopsis": _to_text(raw_plan.get("synopsis"))[:300],
                "entities": entities, "relations": relations}
    if isinstance(payload.get("shots"), list):
        raw_shots = []
        for i, item in enumerate(payload["shots"], 1):
            if not isinstance(item, dict):
                continue
            raw_shots.append({
                "title": item.get("title") or f"镜头{i}",
                "prompt": item.get("prompt") or "",
                "seconds": item.get("seconds"),
                "aspect": item.get("aspect"),
            })
        shots = normalize_shots(raw_shots, row["story"], 0, aspect_default)
    fields: dict = {}
    if plan is not None:
        fields["plan"] = plan
        fields["title"] = plan["title"]
    if shots is not None:
        fields["shots"] = shots
    _update_run(run_id, **fields)
    return get_run(run_id)


def delete_run(run_id: str) -> dict:
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    with QUICK_LOCK:
        was_running = run_id in QUICK_RUNNING
        if was_running:
            QUICK_CANCEL.add(run_id)
    progress = {}
    try:
        progress = json.loads(row.get("progress_json") or "{}")
    except ValueError:
        progress = {}
    if was_running:
        for job in progress.get("jobs") or []:
            if job.get("id"):
                video_runner.cancel_job(job["id"])
        if progress.get("final_id"):
            video_runner.cancel_job(progress["final_id"])
    with db.connect() as conn:
        conn.execute("DELETE FROM quick_runs WHERE id=?", (run_id,))
    return {"deleted": run_id}


# ---------------------------------------------------------------- 视频生成线程
def _append_log(run: str, log_lines: list[str], message: str) -> str:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    log_lines.append(line)
    text = "\n".join(log_lines)[-8000:]
    _update_run(run, log=text)
    return text


def _clamp(val, lo: float, hi: float) -> float:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, n))


def _pct(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _job_row(index: int, kind: str, view: dict | None = None, job_id: str | None = None,
             title: str = "", seconds: float | None = None) -> dict:
    info = video_runner.summarize_job(view) if view else {}
    return {
        "index": index,
        "kind": kind,
        "id": info.get("id") or job_id,
        "title": title,
        "seconds": seconds,
        "status": info.get("status") or "waiting",
        "phase": info.get("phase"),
        "fraction": info.get("fraction"),
        "remaining_seconds": info.get("remaining_seconds"),
        "elapsed_seconds": info.get("elapsed_seconds"),
        "error": info.get("error"),
    }


def _run_video(run_id: str, release_after: bool) -> None:
    log_lines: list[str] = []
    started = time.time()
    row = _get_row(run_id)
    if not row:
        with QUICK_LOCK:
            QUICK_RUNNING.discard(run_id)
        return
    shots = []
    try:
        shots = json.loads(row.get("shots_json") or "[]")
    except ValueError:
        shots = []
    plan_title = row.get("title") or "快速生成"

    def save_progress(**fields) -> None:
        fields["started_at"] = _progress_started(run_id, started)
        _update_run(run_id, progress=fields)

    def cancelled() -> bool:
        with QUICK_LOCK:
            return run_id in QUICK_CANCEL

    with video_runner.GPU_LOCK:
        try:
            if cancelled():
                _append_log(run_id, log_lines, "已取消")
                _update_run(run_id, status="cancelled", error="已取消", progress={"stage": "cancelled", "fraction": 0.0})
                return
            if not shots:
                raise VideoError("没有分镜：请先生成计划")
            vcfg = _video_cfg()
            quality = str(vcfg.get("quality") or "light")
            default_aspect = str(vcfg.get("aspect") or "16:9")
            _update_run(run_id, status="generating", error="",
                        progress={"stage": "stopping_text", "message": "卸载文本模型，让出显存", "fraction": 0.0})
            _append_log(run_id, log_lines, "开始生成视频：先卸载文本模型")

            def on_stage(stage: str, message: str) -> None:
                _append_log(run_id, log_lines, message)
                save_progress(stage=stage, message=message, fraction=0.0)

            video_runner.ensure_video_ready(on_stage)
            if cancelled():
                _update_run(run_id, status="cancelled", error="已取消", progress={"stage": "cancelled", "fraction": 0.0})
                return

            jobs: list[dict] = []
            seeds = int(time.time()) % 100000000
            for i, shot in enumerate(shots):
                prompt = _to_text(shot.get("prompt"))
                if not prompt:
                    prompt = _fallback_prompt(row.get("story") or "")
                aspect = shot.get("aspect") if shot.get("aspect") in ASPECTS else default_aspect
                job = {
                    "ref": f"s{i + 1}",
                    "kind": "generate",
                    "prompt": prompt,
                    "seconds": _clamp(shot.get("seconds"), 1.625, 30.0),
                    "aspect": aspect,
                    "quality": quality if quality in ("light", "medium", "high", "max", "fast") else "light",
                    "seed": seeds + i,
                    "label": f"{plan_title[:24]} 镜头{i + 1}"[:120],
                    "metadata": {"source": "zhujuan-quick", "run_id": run_id, "shot": i + 1},
                    "release_gpu_after": False,
                }
                jobs.append(job)
            clips = [f"@s{i + 1}" for i in range(len(shots))]
            final_name = f"quick-{run_id}-{uuid.uuid4().hex[:6]}"
            jobs.append({
                "ref": "final",
                "kind": "assemble",
                "clips": clips,
                "transition": "cut",
                "name": final_name,
                "label": plan_title[:120],
                "metadata": {"source": "zhujuan-quick", "run_id": run_id},
            })
            stage_rows = [_job_row(i + 1, "generate", None, None, shots[i].get("title") or f"镜头{i + 1}",
                                   shots[i].get("seconds")) for i in range(len(shots))]
            stage_rows.append(_job_row(len(shots) + 1, "assemble", None, None, "合成成片", None))
            _append_log(run_id, log_lines, f"提交 {len(shots)} 个镜头 + 1 个合成任务")
            save_progress(stage="submitting", message="提交任务到 FreeVideo", fraction=0.0, jobs=stage_rows)
            views = video_runner.submit_jobs(jobs)
            for i, view in enumerate(views):
                stage_rows[i]["id"] = view.get("id")
                stage_rows[i]["status"] = view.get("status") or "waiting"
            final_id = views[-1].get("id")
            shot_count = len(shots)
            weights = [max(1.0, _clamp(s.get("seconds"), 1.625, 30.0)) for s in shots]
            total_weight = sum(weights)
            _append_log(run_id, log_lines, f"任务已提交：{shot_count} 个镜头，合成 {final_id}")
            save_progress(stage="generating", message="镜头生成中", fraction=0.0,
                          jobs=stage_rows, final_id=final_id, job_ids=[v.get("id") for v in views])

            shot_views: list[dict | None] = [None] * shot_count
            last_stage_text = ""
            while True:
                if cancelled():
                    for v in views:
                        if v.get("id"):
                            video_runner.cancel_job(v["id"])
                    _append_log(run_id, log_lines, "已取消生成")
                    save_progress(stage="cancelled", message="已取消", jobs=stage_rows)
                    _update_run(run_id, status="cancelled", error="已取消")
                    return
                try:
                    final_view = video_runner.job_view(final_id, 5)
                except VideoError as exc:
                    _append_log(run_id, log_lines, f"查询任务失败（重试）：{exc}")
                    time.sleep(2)
                    continue
                changed = False
                for i in range(shot_count):
                    cur = stage_rows[i]
                    if shot_views[i] is not None and cur["status"] in video_runner.DONE:
                        continue
                    try:
                        sv = video_runner.job_view(cur["id"], 0)
                    except VideoError:
                        continue
                    shot_views[i] = sv
                    info = video_runner.summarize_job(sv)
                    before = (cur["status"], cur["phase"], cur["error"])
                    cur.update({
                        "status": info.get("status") or cur["status"],
                        "phase": info.get("phase"),
                        "fraction": info.get("fraction"),
                        "remaining_seconds": info.get("remaining_seconds"),
                        "elapsed_seconds": info.get("elapsed_seconds"),
                        "error": info.get("error"),
                    })
                    if (cur["status"], cur["phase"], cur["error"]) != before:
                        changed = True
                        if cur["status"] in ("running", "succeeded", "failed", "cancelled"):
                            if cur["phase"] or cur["status"] != "running":
                                _append_log(run_id, log_lines,
                                            f"镜头{i + 1}：{cur['phase'] or cur['status']}"
                                            + (f"（{cur['error']}）" if cur["error"] else ""))
                final_info = video_runner.summarize_job(final_view)
                frow = stage_rows[-1]
                fb = (frow["status"], frow["phase"])
                frow.update({
                    "status": final_info.get("status") or frow["status"],
                    "phase": final_info.get("phase"),
                    "fraction": final_info.get("fraction"),
                    "remaining_seconds": final_info.get("remaining_seconds"),
                    "elapsed_seconds": final_info.get("elapsed_seconds"),
                    "error": final_info.get("error"),
                })
                if (frow["status"], frow["phase"]) != fb and frow["status"] != "waiting":
                    _append_log(run_id, log_lines, f"合成：{frow['phase'] or frow['status']}")
                # 汇总进度
                done_w = 0.0
                remaining_total = 0.0
                remaining_known = True
                for i in range(shot_count):
                    fr = _pct(stage_rows[i].get("fraction"))
                    if stage_rows[i]["status"] == "succeeded":
                        done_w += weights[i]
                    else:
                        done_w += weights[i] * fr
                        rem = stage_rows[i].get("remaining_seconds")
                        if rem is None:
                            remaining_known = False
                        else:
                            remaining_total += float(rem)
                gen_fraction = done_w / total_weight if total_weight else 0.0
                if final_info.get("status") == "succeeded":
                    fraction = 1.0
                elif final_info.get("status") in ("running", "queued", "waiting"):
                    if all(stage_rows[i]["status"] == "succeeded" for i in range(shot_count)):
                        fraction = 0.94 + 0.06 * _pct(final_info.get("fraction"))
                    else:
                        fraction = min(0.94, gen_fraction * 0.94)
                else:
                    fraction = min(0.94, gen_fraction * 0.94)
                if final_info.get("status") == "succeeded":
                    stage, message = "done", "合成完成"
                elif final_info.get("status") in ("failed", "cancelled", "interrupted"):
                    stage, message = "error", "任务失败"
                elif all(stage_rows[i]["status"] == "succeeded" for i in range(shot_count)):
                    stage, message = "assembling", "正在合成成片"
                else:
                    running_idx = next((i + 1 for i in range(shot_count) if stage_rows[i]["status"] == "running"), None)
                    stage = "generating"
                    message = f"镜头 {running_idx} 生成中" if running_idx else "镜头排队/生成中"
                elapsed = final_info.get("elapsed_seconds") or round(time.time() - started, 1)
                remaining = final_info.get("remaining_seconds") if final_info.get("status") == "running" else None
                if remaining is None and remaining_known and stage_rows and not all(
                        stage_rows[i]["status"] == "succeeded" for i in range(shot_count)):
                    remaining = round(remaining_total, 1)
                if message != last_stage_text:
                    last_stage_text = message
                    _append_log(run_id, log_lines, f"状态：{message}")
                save_progress(stage=stage, message=message, fraction=round(fraction, 4),
                              elapsed_seconds=elapsed, remaining_seconds=remaining,
                              jobs=stage_rows, final_id=final_id, job_ids=[v.get("id") for v in views],
                              phase=final_info.get("phase"))
                status = final_info.get("status")
                if status in video_runner.DONE:
                    if status == "succeeded":
                        lib = video_runner.library_of(final_view)
                        if not lib:
                            raise VideoError("任务完成但没有返回成片位置")
                        _append_log(run_id, log_lines, f"成片已保存：{lib['library_id']}")
                        save_progress(stage="done", message="生成完成", fraction=1.0, elapsed_seconds=elapsed,
                                      remaining_seconds=0, jobs=stage_rows, final_id=final_id,
                                      job_ids=[v.get("id") for v in views], phase=final_info.get("phase"))
                        _update_run(run_id, status="done", video=lib, error="")
                    else:
                        err_msg = final_info.get("error") or next(
                            (stage_rows[i].get("error") for i in range(shot_count) if stage_rows[i].get("error")),
                            "") or f"视频任务结束：{status}"
                        failed_idx = next((i + 1 for i in range(shot_count)
                                           if stage_rows[i]["status"] in ("failed", "cancelled", "interrupted")), None)
                        if failed_idx:
                            err_msg = f"镜头{failed_idx}失败：{stage_rows[failed_idx - 1].get('error') or stage_rows[failed_idx - 1]['status']}"
                        _append_log(run_id, log_lines, f"失败：{err_msg}")
                        save_progress(stage="error", message="生成失败", fraction=round(fraction, 4),
                                      jobs=stage_rows, final_id=final_id, job_ids=[v.get("id") for v in views])
                        _update_run(run_id, status="error", error=err_msg)
                    return
        except VideoError as exc:
            _append_log(run_id, log_lines, f"失败：{exc}")
            _update_run(run_id, status="error", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            _append_log(run_id, log_lines, f"异常：{exc}")
            _update_run(run_id, status="error", error=f"快速生成失败：{exc}")
        finally:
            if release_after:
                try:
                    freevideo.release()
                    _append_log(run_id, log_lines, "已释放视频显存")
                except Exception:  # noqa: BLE001
                    pass
            with QUICK_LOCK:
                QUICK_RUNNING.discard(run_id)
                QUICK_CANCEL.discard(run_id)


def _progress_started(run_id: str, started: float) -> str:
    row = _get_row(run_id)
    if row:
        try:
            prev = json.loads(row.get("progress_json") or "{}")
            if prev.get("started_at"):
                return prev["started_at"]
        except ValueError:
            pass
    return datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S")


def start_video(run_id: str, release_after: bool | None = None) -> dict:
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("这个任务正在生成视频")
        QUICK_RUNNING.add(run_id)
        QUICK_CANCEL.discard(run_id)
    vcfg = _video_cfg()
    release = bool(vcfg.get("release_after")) if release_after is None else bool(release_after)
    _update_run(run_id, status="generating", error="", progress={
        "stage": "queued", "message": "排队中", "fraction": 0.0,
        "started_at": _now_text(), "jobs": [],
    }, log="")
    threading.Thread(target=_run_video, args=(run_id, release), daemon=True,
                     name=f"zj-quick-{run_id}").start()
    return get_run(run_id)


# ---------------------------------------------------------------- 存为作品
def save_as_project(run_id: str) -> dict:
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    if row.get("project_id"):
        return {"project_id": row["project_id"], "quick": get_run(run_id), "created": False}
    with SAVE_LOCK:
        row = _get_row(run_id)
        if not row:
            raise KeyError(run_id)
        if row.get("project_id"):
            return {"project_id": row["project_id"], "quick": get_run(run_id), "created": False}
        try:
            plan = json.loads(row.get("plan_json") or "{}")
        except ValueError:
            plan = {}
        title = _to_text(plan.get("title")) or row["title"] or "未命名作品"
        story = row.get("story") or ""
        entities = normalize_entities(plan.get("entities"))
        relations = normalize_relations(plan.get("relations"), entities)
        t = db.now()
        with db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO projects(title, synopsis, status, created_at, updated_at) VALUES(?,?,?,?,?)",
                (title, story[:500], "draft", t, t),
            )
            pid = cur.lastrowid
            cur = conn.execute(
                'INSERT INTO volumes(project_id, title, "order", created_at) VALUES(?,?,?,?)',
                (pid, "第一卷", 0, t),
            )
            vid = cur.lastrowid
            conn.execute(
                'INSERT INTO chapters(project_id, volume_id, title, content, "order", summary, status, created_at, updated_at) '
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (pid, vid, "第一章", story, 0, plan.get("synopsis") or "", "draft", t, t),
            )
            name_to_id: dict[str, int] = {}
            for ent in entities:
                cur = conn.execute(
                    "INSERT INTO entities(project_id, kind, name, card_json, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                    (pid, ent["kind"], ent["name"], json.dumps(ent["card"], ensure_ascii=False), t, t),
                )
                name_to_id[ent["name"]] = cur.lastrowid
            for rel in relations:
                a, b = name_to_id.get(rel["from"]), name_to_id.get(rel["to"])
                if a and b and a != b:
                    conn.execute(
                        "INSERT INTO relations(project_id, from_id, to_id, kind, strength, note) VALUES(?,?,?,?,?,?)",
                        (pid, a, b, rel.get("kind") or "关系", 0, rel.get("note") or ""),
                    )
            conn.execute("UPDATE quick_runs SET project_id=?, updated_at=? WHERE id=?", (pid, db.now(), run_id))
        return {"project_id": pid, "quick": get_run(run_id), "created": True}
