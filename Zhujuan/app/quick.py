"""快速生成：故事 → 文本模型出设定卡/关系/分镜 → FreeVideo 批量出片 → 可存为作品。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import config, db, freevideo, inference, model_manager, video_runner
from .freevideo import VideoError

QUICK_LOCK = threading.Lock()
QUICK_RUNNING: set[str] = set()
QUICK_CANCEL: set[str] = set()
SAVE_LOCK = threading.Lock()
PLAN_LOCK = threading.Lock()
REF_LOCK = threading.Lock()
REF_RUNNING: set[str] = set()
REF_CANCEL: set[str] = set()
REF_JOBS: dict[str, list[str]] = {}

ENTITY_KINDS = ("character", "place", "item", "faction")
REF_LABELS = ("face", "front", "side", "back", "other")
REF_LABEL_ALIASES = {
    "face": "face", "脸部": "face", "正脸": "face",
    "front": "front", "正面": "front", "全身": "front",
    "side": "side", "侧面": "side", "three_quarter": "side",
    "back": "back", "背面": "back",
    "other": "other", "其他": "other", "sheet": "other", "scene": "other", "prop": "other",
}
REF_PRIORITY = {"face": 0, "front": 1, "side": 2, "back": 3, "other": 4}
MAX_REFS_PER_ENTITY = 8
MAX_REFS_PER_SUBJECT = 2
MAX_REFERENCES = 32
MAX_REF_BYTES = 20 * 1024 * 1024
REF_RUN_RE = re.compile(r"^[0-9a-f]{8,32}$")
REF_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")
CAST_KINDS = {"character": "character", "place": "setting", "item": "prop", "faction": "setting"}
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


def _ref_label(value) -> str:
    key = str(value or "").strip().lower()
    return REF_LABEL_ALIASES.get(key, "other")


def _image_ext(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ValueError("参考图只支持 PNG / JPEG / WebP")


def _ref_path(file: str) -> Path | None:
    """把参考图相对路径解析到 data/assets/refs 内；越界或不存在返回 None。"""
    base = config.REFS.resolve()
    try:
        path = (base / str(file or "")).resolve()
        path.relative_to(base)
    except (ValueError, OSError):
        return None
    return path if path.is_file() else None


def _ref_root(run_id: str) -> Path:
    if not REF_RUN_RE.fullmatch(run_id or ""):
        raise ValueError("非法的记录编号")
    return config.REFS / run_id


def _clean_refs(items, run_id: str | None) -> list[dict]:
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for raw in items:
        if not isinstance(raw, dict) or not run_id:
            continue
        rid = str(raw.get("id") or "")
        file = str(raw.get("file") or "")
        if not REF_ID_RE.fullmatch(rid) or not file.startswith(run_id + "/"):
            continue
        if not REF_ID_RE.fullmatch(Path(file).name.split(".", 1)[0]):
            continue
        if _ref_path(file) is None:
            continue
        ref = {
            "id": rid,
            "file": file,
            "name": _to_text(raw.get("name"))[:120] or Path(file).name,
            "label": _ref_label(raw.get("label")),
            "source": "generated" if raw.get("source") == "generated" else "upload",
            "confirmed": bool(raw.get("confirmed")),
            "created_at": str(raw.get("created_at") or ""),
        }
        if raw.get("fv_src"):
            ref["fv_src"] = str(raw.get("fv_src"))[:300]
        if raw.get("fv_file"):
            ref["fv_file"] = str(raw.get("fv_file"))[:300]
        out.append(ref)
        if len(out) >= MAX_REFS_PER_ENTITY:
            break
    return out


def normalize_entities(items, *, run_id: str | None = None, existing: list[dict] | None = None) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    old = {str(e.get("name")): e for e in (existing or []) if isinstance(e, dict) and e.get("name")}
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
        visual = _to_text(raw.get("visual_prompt") or raw.get("ref_prompt"))[:600]
        if not visual and kind != "character":
            visual = _to_text(card.get("appearance") or card.get("personality"))[:600]
        prev = old.get(name)
        if prev is None and existing and len(out) < len(existing) and isinstance(existing[len(out)], dict):
            # 前端改名时按位置保住参考图与 FreeVideo 卡片绑定
            cand = existing[len(out)]
            if cand.get("kind") == kind and (cand.get("refs") or cand.get("cast_id")):
                prev = cand
        prev = prev or {}
        cast_id = _to_text(prev.get("cast_id"))[:80]
        refs = _clean_refs(prev.get("refs"), run_id)
        entity = {"name": name[:60], "kind": kind, "card": card, "visual_prompt": visual, "refs": refs}
        if cast_id:
            entity["cast_id"] = cast_id
        if isinstance(prev.get("ref_status"), dict):
            entity["ref_status"] = prev["ref_status"]
        out.append(entity)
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


def _shot_cast(raw, names: list[str]) -> list[str]:
    value = raw.get("cast") if isinstance(raw, dict) else None
    if isinstance(value, str):
        value = re.split(r"[,，、\s]+", value)
    out: list[str] = []
    if isinstance(value, list):
        for item in value:
            name = _to_text(item)
            if name in names and name not in out:
                out.append(name)
    return out


def normalize_shots(items, story: str, requested: int, aspect_default: str,
                    entity_names: list[str] | None = None, limit: int = 8) -> list[dict]:
    names = list(entity_names or [])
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
                "cast": _shot_cast(raw, names),
            })
            if len(out) >= limit:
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
            "cast": [],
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
    shots = normalize_shots(data.get("shots"), story, requested_shots, aspect_default,
                            [e["name"] for e in entities])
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
        '"fear": "恐惧", "secret": "秘密", "bottom": "底线"}, '
        '"visual_prompt": "English visual description of how this entity looks (face, hair, build, clothes, colors; for places/items the look alone)"}],\n'
        '  "relations": [{"from": "实体A的名字", "to": "实体B的名字", "kind": "关系（如 师徒/敌对/守护）", "note": "简短说明"}],\n'
        '  "shots": [{"index": 1, "title": "镜头中文小标题", "prompt": "英文视频提示词", "seconds": 3, "aspect": "16:9", "cast": ["出场实体名字"]}]\n'
        "}\n"
        "要求：\n"
        f"1. entities 4–8 个，至少 1 个 character；地点/道具/势力也各自建卡；非人物的 card 用 appearance 或 personality 写描述即可。\n"
        "   每个实体都要有 visual_prompt：用英文稳定描述外观，人物写清年龄感、性别、脸型、发型发色、体型、服装与配饰；"
        "生成角色参考图会直接用它，画面里不要写文字/水印。\n"
        "2. relations 的 from/to 必须与 entities 的 name 完全一致；没有关系就给空数组。\n"
        f"3. shots 恰好 {shots} 个，index 从 1 递增；每个镜头 seconds 取 2–5 秒；aspect 用 \"{_aspect_default()}\" 或 \"9:16\"；"
        "cast 写这一镜出场的实体 name 列表（名字与 entities 完全一致，至少包含镜头里出现的角色）。\n"
        "4. shots[].prompt 必须是英文 FreeVideo H3 提示词，单个镜头格式：\n"
        "   integrated_multimodal_description: [Shot 1] 以英文写风格、构图、光线、人物动作、环境细节；"
        "人物直接用实体 name 称呼（系统会替换成 <Subject N> 并绑定参考图），不要编造名字；"
        "若有人物对白，写成 The woman (S1) says: <d>[Chinese] 台词</d>，不要把台词放进普通引号。\n"
        "   （空行）overall_soundscape: 英文环境音描述。\n"
        "   （空行）non_diegetic_music: 英文配乐描述。\n"
        "5. 全部中文内容用中文写，prompt / visual_prompt 用英文写；不要编造与故事无关的内容。"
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
        "kind": row.get("kind") or "quick",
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
    for ent in plan.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        ent.setdefault("visual_prompt", "")
        refs = ent.get("refs") if isinstance(ent.get("refs"), list) else []
        ent["refs"] = [dict(r, url=f"/api/quick/{row['id']}/refs/{r.get('id')}") for r in refs
                       if isinstance(r, dict) and r.get("id")]
    for shot in shots:
        if isinstance(shot, dict):
            shot.setdefault("cast", [])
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
    from . import film
    film.reconcile_stale()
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
    from . import film
    if film.has_planning():
        raise ValueError("有长片正在规划分镜，等它结束再规划短片")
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
    from . import film
    with QUICK_LOCK:
        for it in items:
            it["running"] = it["id"] in QUICK_RUNNING or (
                it.get("kind") == "film" and film.is_busy(it["id"]))
    return items


def _settle_ref_status(run: dict) -> dict:
    """参考图生成线程不在跑了（后端重启过），把停在 running 的状态改成错误。"""
    changed = False
    for ent in (run.get("plan") or {}).get("entities") or []:
        if not isinstance(ent, dict):
            continue
        status = ent.get("ref_status")
        if not isinstance(status, dict) or status.get("state") != "running":
            continue
        if _ref_key(run["id"], str(ent.get("name") or "")) in REF_RUNNING:
            continue
        status = dict(status, state="error", step="参考图生成中断",
                      error="后端重启导致参考图生成中断，可重新生成", finished_at=_now_text())
        ent["ref_status"] = status
        changed = True
    if changed:
        _update_run(run["id"], plan=run.get("plan") or {})
    return run


def get_run(run_id: str) -> dict:
    reconcile_stale()
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    run = _decode_row(row, detail=True)
    run = _settle_ref_status(run)
    with QUICK_LOCK:
        running = run_id in QUICK_RUNNING
    if run.get("kind") == "film" and not running:
        from . import film
        running = film.is_busy(run_id)
    run["running"] = running
    return run


def save_edits(run_id: str, payload: dict) -> dict:
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能改分镜")
    vcfg = _video_cfg()
    aspect_default = vcfg.get("aspect") or "16:9"
    plan = None
    shots = None
    with PLAN_LOCK:
        row = _get_row(run_id)
        if not row:
            raise KeyError(run_id)
        try:
            old_plan = json.loads(row.get("plan_json") or "{}") or {}
        except ValueError:
            old_plan = {}
        if isinstance(payload.get("plan"), dict):
            raw_plan = payload["plan"]
            title = _to_text(raw_plan.get("title")) or row["title"]
            entities = normalize_entities(raw_plan.get("entities"), run_id=run_id,
                                          existing=old_plan.get("entities") or [])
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
                    "cast": item.get("cast"),
                })
            names = [e["name"] for e in (plan or old_plan).get("entities") or [] if isinstance(e, dict) and e.get("name")]
            shots = normalize_shots(raw_shots, row["story"], 0, aspect_default, names)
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
    if (row.get("kind") or "quick") == "film":
        try:
            from . import film
            film.cancel_run(run_id)
        except Exception:  # noqa: BLE001
            pass
    if was_running:
        for job in progress.get("jobs") or []:
            if job.get("id"):
                video_runner.cancel_job(job["id"])
        if progress.get("final_id"):
            video_runner.cancel_job(progress["final_id"])
    with REF_LOCK:
        for key in [k for k in REF_RUNNING if k.startswith(run_id + ":")]:
            REF_CANCEL.add(key)
            for job_id in REF_JOBS.get(key) or []:
                video_runner.cancel_job(job_id)
    with db.connect() as conn:
        conn.execute("DELETE FROM quick_runs WHERE id=?", (run_id,))
    if REF_RUN_RE.fullmatch(run_id or ""):
        shutil.rmtree(config.REFS / run_id, ignore_errors=True)
    return {"deleted": run_id}


# ---------------------------------------------------------------- 角色参考图与视觉卡
def _load_plan(row: dict) -> dict:
    try:
        plan = json.loads(row.get("plan_json") or "{}")
    except ValueError:
        plan = {}
    if not isinstance(plan, dict):
        plan = {}
    plan.setdefault("entities", [])
    plan.setdefault("relations", [])
    return plan


def _find_entity(plan: dict, name: str) -> dict:
    for ent in plan.get("entities") or []:
        if isinstance(ent, dict) and ent.get("name") == name:
            return ent
    raise KeyError(name)


def _ref_key(run_id: str, entity: str) -> str:
    return f"{run_id}:{entity}"


def _ref_busy(run_id: str, entity: str | None = None) -> bool:
    with REF_LOCK:
        if entity is not None:
            return _ref_key(run_id, entity) in REF_RUNNING
        return any(k.startswith(run_id + ":") for k in REF_RUNNING)


def _update_plan(run_id: str, mutate) -> dict:
    with PLAN_LOCK:
        row = _get_row(run_id)
        if not row:
            raise KeyError(run_id)
        plan = _load_plan(row)
        mutate(plan)
        _update_run(run_id, plan=plan)
    return get_run(run_id)


def _save_ref_bytes(run_id: str, entity_name: str, data: bytes, name: str, label: str,
                    source: str = "upload", confirmed: bool = True) -> dict:
    data = bytes(data or b"")
    if not data:
        raise ValueError("参考图是空的")
    if len(data) > MAX_REF_BYTES:
        raise ValueError("参考图太大（单张最大 20MB）")
    ext = _image_ext(data)
    root = _ref_root(run_id)
    root.mkdir(parents=True, exist_ok=True)
    rid = uuid.uuid4().hex[:12]
    rel = f"{run_id}/{rid}.{ext}"
    target = root / f"{rid}.{ext}"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return {
        "id": rid,
        "file": rel,
        "name": Path(name or f"ref.{ext}").name[:120],
        "label": _ref_label(label),
        "source": "generated" if source == "generated" else "upload",
        "confirmed": bool(confirmed),
        "created_at": _now_text(),
    }


def add_ref(run_id: str, entity_name: str, filename: str, data: bytes, label: str = "other") -> dict:
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能改参考图")
    saved: dict = {}

    def mutate(plan: dict) -> None:
        ent = _find_entity(plan, entity_name)
        refs = ent.setdefault("refs", [])
        if len(refs) >= MAX_REFS_PER_ENTITY:
            raise ValueError(f"每个实体最多 {MAX_REFS_PER_ENTITY} 张参考图，先删掉不用的")
        saved.update(_save_ref_bytes(run_id, entity_name, data, filename, label, "upload", True))
        refs.append(saved)

    return _update_plan(run_id, mutate)


def confirm_ref(run_id: str, entity_name: str, ref_id: str, confirmed: bool = True) -> dict:
    def mutate(plan: dict) -> None:
        ent = _find_entity(plan, entity_name)
        ref = next((r for r in ent.get("refs") or [] if r.get("id") == ref_id), None)
        if ref is None:
            raise KeyError(ref_id)
        ref["confirmed"] = bool(confirmed)

    return _update_plan(run_id, mutate)


def delete_ref(run_id: str, entity_name: str, ref_id: str) -> dict:
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能改参考图")
    removed: list[str] = []

    def mutate(plan: dict) -> None:
        ent = _find_entity(plan, entity_name)
        refs = ent.get("refs") or []
        kept = [r for r in refs if r.get("id") != ref_id]
        if len(kept) == len(refs):
            raise KeyError(ref_id)
        dropped = [r for r in refs if r.get("id") == ref_id]
        removed.extend(str(r.get("file") or "") for r in dropped)
        ent["refs"] = kept

    run = _update_plan(run_id, mutate)
    for rel in removed:
        path = _ref_path(rel)
        if path is not None:
            path.unlink(missing_ok=True)
    return run


def ref_file_path(run_id: str, ref_id: str) -> Path | None:
    row = _get_row(run_id)
    if not row:
        return None
    plan = _load_plan(row)
    for ent in plan.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        for ref in ent.get("refs") or []:
            if isinstance(ref, dict) and ref.get("id") == ref_id:
                path = _ref_path(ref.get("file"))
                return path if path is not None else None
    return None


def _entity_visual(entity: dict) -> str:
    text = _to_text(entity.get("visual_prompt"))
    if not text:
        card = entity.get("card") or {}
        text = _to_text(card.get("appearance") or card.get("personality"))
    return re.sub(r"\s+", " ", text).strip()


def _cast_kind(entity: dict) -> str:
    return CAST_KINDS.get(entity.get("kind") or "character", "character")


def _cast_card_matches(card: dict, name: str, description: str) -> bool:
    return (card.get("name") or "") == name and (card.get("description") or "") == (description or None)


def _ensure_cast_card(entity: dict) -> str:
    """确保 FreeVideo 人物库里有一张和实体对应的卡，返回卡 id；卡名或描述变了就 PATCH 过去。"""
    name = str(entity.get("name") or "").strip()
    description = (_entity_visual(entity)[:1500] or None)
    cast_id = str(entity.get("cast_id") or "")
    if cast_id:
        try:
            card = freevideo.api("GET", f"/cast/{cast_id}", timeout=60)
            if card and card.get("id"):
                if _cast_card_matches(card, name, description):
                    return cast_id
                freevideo.api("PATCH", f"/cast/{cast_id}", {
                    "revision": card.get("revision") or 1,
                    "name": name, "description": description,
                }, timeout=60)
                return cast_id
        except VideoError as exc:
            if exc.status != 404:
                raise
    kind = _cast_kind(entity)
    payload = {"name": name, "kind": kind, "description": description}
    card = freevideo.api("POST", "/cast", payload, timeout=90)
    cid = str((card or {}).get("id") or "")
    if not cid:
        raise VideoError("FreeVideo 创建人物卡没有返回编号")
    return cid


def _parse_card_media(card: dict) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for key in ("images", "candidates"):
        for row in (card or {}).get(key) or []:
            media = row.get("media") if isinstance(row, dict) else None
            if isinstance(media, dict) and media.get("file"):
                rows[str(media["file"])] = row
    return rows


def generate_refs(run_id: str, entity_name: str, face: bool | None = None) -> dict:
    """后台用 FreeVideo 的 cast.generate 生成候选参考图（H3 回退模式；图片模型就绪时自动走图片模型）。"""
    row = _get_row(run_id)
    if not row:
        raise KeyError(run_id)
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能生成参考图")
    plan = _load_plan(row)
    ent = _find_entity(plan, entity_name)
    if len(ent.get("refs") or []) >= MAX_REFS_PER_ENTITY:
        raise ValueError(f"参考图已达上限（{MAX_REFS_PER_ENTITY} 张），先删掉不用的再生成")
    key = _ref_key(run_id, entity_name)
    with REF_LOCK:
        if key in REF_RUNNING:
            raise ValueError("这个实体的参考图正在生成")
        REF_RUNNING.add(key)
        REF_CANCEL.discard(key)
        REF_JOBS.pop(key, None)
    use_face = (ent.get("kind") == "character") if face is None else bool(face)

    def mark(**fields) -> None:
        def mutate(p: dict) -> None:
            try:
                e = _find_entity(p, entity_name)
            except KeyError:
                return
            status = dict(e.get("ref_status") or {})
            status.update(fields)
            e["ref_status"] = status
        try:
            _update_plan(run_id, mutate)
        except KeyError:
            pass

    def cancelled() -> bool:
        with REF_LOCK:
            return key in REF_CANCEL

    mark(state="running", step="准备视频模型", error="", started_at=_now_text(),
         face=use_face, finished_at="", source="")
    threading.Thread(target=_run_generate_refs, args=(run_id, entity_name, use_face, key),
                     daemon=True, name=f"zj-ref-{run_id[:6]}").start()
    return get_run(run_id)


def _run_generate_refs(run_id: str, entity_name: str, use_face: bool, key: str) -> None:
    def cancelled() -> bool:
        with REF_LOCK:
            return key in REF_CANCEL

    def mark(**fields) -> None:
        def mutate(p: dict) -> None:
            try:
                e = _find_entity(p, entity_name)
            except KeyError:
                return
            status = dict(e.get("ref_status") or {})
            status.update(fields)
            e["ref_status"] = status
        try:
            _update_plan(run_id, mutate)
        except KeyError:
            pass

    imported: list[dict] = []
    try:
        row = _get_row(run_id)
        if not row:
            return
        plan = _load_plan(row)
        try:
            ent = _find_entity(plan, entity_name)
        except KeyError:
            return
        if not _entity_visual(ent):
            raise ValueError("先填视觉描述（英文外观描述），再生成参考图")
        with video_runner.GPU_LOCK:
            try:
                if cancelled():
                    mark(state="cancelled", step="已取消", finished_at=_now_text())
                    return
                mark(step="载入视频模型")
                video_runner.ensure_video_ready(None, lambda m: mark(step=m))
                if cancelled():
                    mark(state="cancelled", step="已取消", finished_at=_now_text())
                    return
                mark(step="创建 FreeVideo 人物卡")
                cast_id = _ensure_cast_card(ent)
                if not ent.get("cast_id") or ent.get("cast_id") != cast_id:
                    def bind_cast(p: dict) -> None:
                        try:
                            _find_entity(p, entity_name)["cast_id"] = cast_id
                        except KeyError:
                            pass
                    try:
                        _update_plan(run_id, bind_cast)
                    except KeyError:
                        pass
                before_card = freevideo.api("GET", f"/cast/{cast_id}", timeout=60)
                before_files = set(_parse_card_media(before_card))
                mark(step="提交参考图生成任务", cast_id=cast_id)
                body: dict = {"replace": False, "face": use_face}
                started = freevideo.api("POST", f"/cast/{cast_id}/generate", body, timeout=120)
                job_ids = [str(j) for j in (started.get("jobs") or [started.get("job")]) if j]
                if not job_ids:
                    raise VideoError("FreeVideo 没有返回参考图任务编号")
                started_card = started.get("card") or {}
                source = ((started_card.get("generating") or {}).get("source")) or ""
                with REF_LOCK:
                    REF_JOBS[key] = list(job_ids)
                if cancelled():
                    for jid in job_ids:
                        video_runner.cancel_job(jid)
                    mark(state="cancelled", step="已取消", finished_at=_now_text())
                    return
                mark(step="生成参考图（H3 回退，较慢）" if source == "video" else "生成参考图",
                     source=source, job_ids=job_ids)
                # 等任务结束，再等调度器把图片落到卡片上
                card = started_card
                while True:
                    if cancelled():
                        for jid in job_ids:
                            video_runner.cancel_job(jid)
                        mark(state="cancelled", step="已取消", finished_at=_now_text())
                        return
                    try:
                        card = freevideo.api("GET", f"/cast/{cast_id}", timeout=60)
                    except VideoError:
                        time.sleep(3)
                        continue
                    generating = card.get("generating") or {}
                    pending_jobs = [str(j) for j in generating.get("jobs") or job_ids]
                    if not generating:
                        break
                    # 查一下任务状态，给前端一个阶段提示
                    try:
                        view = video_runner.job_view(pending_jobs[0], 0)
                        info = video_runner.summarize_job(view)
                        step = info.get("phase") or info.get("status") or "生成中"
                        mark(step=f"生成参考图：{step}", phase=info.get("phase"),
                             fraction=info.get("fraction"), elapsed_seconds=info.get("elapsed_seconds"),
                             remaining_seconds=info.get("remaining_seconds"), job_ids=pending_jobs)
                    except VideoError:
                        pass
                    time.sleep(3)
                if cancelled():
                    mark(state="cancelled", step="已取消", finished_at=_now_text())
                    return
                after_rows = _parse_card_media(card)
                fresh = [(file, row) for file, row in after_rows.items() if file not in before_files]
                if not fresh:
                    err = card.get("generate_error") or {}
                    if isinstance(err, dict):
                        detail = err.get("error_zh") or err.get("message") or err.get("code") or ""
                    else:
                        detail = str(err or "")
                    raise VideoError(detail or "FreeVideo 没有产出新的参考图")
                mark(step="下载参考图到烛卷")
                for fv_file, row in fresh:
                    if cancelled():
                        mark(state="cancelled", step="已取消", finished_at=_now_text(), imported=len(imported))
                        return
                    media = row.get("media") or {}
                    try:
                        data = freevideo.media_download(media, timeout=180)
                        label = row.get("label") if row.get("label") in REF_LABELS else "other"
                        saved = _save_ref_bytes(run_id, entity_name, data, Path(fv_file).name,
                                                label, "generated", False)
                        saved["fv_src"] = str(fv_file)[:300]
                        imported.append(saved)
                    except Exception as exc:  # noqa: BLE001 - 单张下载失败不影响其他帧
                        mark(step=f"下载参考图失败（继续其他帧）：{exc}")
                if not imported:
                    raise VideoError("参考图下载失败")
                def add_generated(p: dict) -> None:
                    e = _find_entity(p, entity_name)
                    refs = e.setdefault("refs", [])
                    for item in imported:
                        if len(refs) >= MAX_REFS_PER_ENTITY:
                            break
                        refs.append(item)
                _update_plan(run_id, add_generated)
                mark(state="done", step=f"已生成 {len(imported)} 张候选参考图，请查看并确认",
                     finished_at=_now_text(), imported=len(imported), fraction=1.0,
                     remaining_seconds=0)
            finally:
                try:
                    if bool(_video_cfg().get("release_after", True)):
                        freevideo.release()
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        mark(state="error", step="参考图生成失败", error=str(exc), finished_at=_now_text())
    finally:
        with REF_LOCK:
            REF_RUNNING.discard(key)
            REF_CANCEL.discard(key)
            REF_JOBS.pop(key, None)


def cancel_refs(run_id: str, entity_name: str) -> dict:
    key = _ref_key(run_id, entity_name)
    with REF_LOCK:
        if key in REF_RUNNING:
            REF_CANCEL.add(key)
            for job_id in REF_JOBS.get(key) or []:
                video_runner.cancel_job(job_id)
    return get_run(run_id)


def missing_character_refs(plan: dict) -> list[str]:
    missing: list[str] = []
    for ent in plan.get("entities") or []:
        if not isinstance(ent, dict) or ent.get("kind") != "character":
            continue
        refs = ent.get("refs") or []
        if not any(isinstance(r, dict) and r.get("confirmed") for r in refs):
            missing.append(str(ent.get("name") or "?"))
    return missing


# ---------------------------------------------------------------- 参考图 → ref2va 提示词
def _one_line(text: str) -> str:
    return re.sub(r"[ \t]*[\r\n][ \t\r\n]*", " ", (text or "").strip().rstrip("."))


def _replace_name(text: str, name: str, tag: str) -> str:
    if not name:
        return text
    if re.search(r"[\u3400-\u9fff]", name):
        pattern = r"(?<![A-Za-z0-9_<])" + re.escape(name) + r"(?![A-Za-z0-9_])"
    else:
        pattern = r"(?<![\w<])" + re.escape(name) + r"(?!\w)"
    return re.sub(pattern, tag, text, flags=re.I)


def _split_prompt(text: str) -> tuple[str, str, str]:
    raw = (text or "").strip()
    head = "integrated_multimodal_description:"
    if raw.startswith(head):
        raw = raw[len(head):].lstrip()
    if "\n\noverall_soundscape:" in raw:
        body, rest = raw.split("\n\noverall_soundscape:", 1)
    else:
        body, rest = raw, ""
    sound, music = "Natural ambient sound matching the scene.", "N/A"
    had_music = False
    if "\n\nnon_diegetic_music:" in rest:
        rest, music = rest.split("\n\nnon_diegetic_music:", 1)
        had_music = True
    sound_part = rest.strip()
    if sound_part.lower().startswith("overall_soundscape:"):
        sound_part = sound_part[len("overall_soundscape:"):].strip()
    if sound_part:
        sound = sound_part
    music_part = music.strip()
    if had_music and music_part:
        music = music_part
    elif not had_music:
        music = "N/A"
    return body.strip(), sound, music


def _ref2va_prompt(text: str, subjects: list[dict], places: list[dict]) -> str:
    """按 FreeVideo 的 ref2va 六段式重写镜头提示词；subjects 为角色（带图片范围），places 为场景/道具。"""
    body, sound, music = _split_prompt(text)
    # 角色名先替换成 <Subject N>（长名优先）
    for sub in sorted(subjects, key=lambda s: -len(s["name"])):
        body = _replace_name(body, sub["name"], f"<Subject {sub['number']}>")
    definitions: list[str] = []
    if subjects:
        parts: list[str] = []
        for sub in subjects:
            text_line = f"<Subject {sub['number']}> is {sub['name']}"
            desc = _one_line(sub.get("description") or "")
            text_line += (f": {desc}." if desc else ".")
            tags: list[str] = []
            nums = sub.get("pictures") or []
            if nums:
                ranges: list[tuple[int, int]] = []
                for n in nums:
                    if ranges and n == ranges[-1][1] + 1:
                        ranges[-1] = (ranges[-1][0], n)
                    else:
                        ranges.append((n, n))
                shown = ", ".join(f"<Picture {a}>" if a == b else f"<Picture {a}> to <Picture {b}>" for a, b in ranges)
                single = len(ranges) == 1 and ranges[0][0] == ranges[0][1]
                tags.append(f"{shown} show{'s' if single else ''} its appearance")
            if tags:
                text_line += " " + "; ".join(tags) + "."
            parts.append(text_line)
        definitions.append("subject_definitions: " + " ".join(parts))
    for place in places:
        kind_label = "setting" if place.get("kind") != "item" else "prop"
        desc = _one_line(place.get("description") or "")
        line = f"{kind_label}: {place['name']}" + (f": {desc}" if desc else "") + "."
        line += f" <Picture {place['picture']}> shows the {'place' if kind_label == 'setting' else 'object'}."
        definitions.append(line)
    prefix = " ".join(definitions)
    if not prefix:
        return text
    marks = [(m.start(), int(m.group(1))) for m in re.finditer(r"\[Shot (\d+)\]", body)]
    total = len(marks)

    def appears(number: int) -> str:
        tag = f"<Subject {number}>"
        shots = [n for i, (at, n) in enumerate(marks)
                 if tag in body[at:marks[i + 1][0] if i + 1 < total else len(body)]]
        if not shots:
            return "the story"
        if total and len(shots) == total:
            return "all shots"
        return ", ".join(f"[Shot {n}]" for n in shots)

    first = re.sub(r"\[Shot \d+\](?: At [\d:.]+,)?\s*", "", body.split("\n")[0]).strip()
    if len(first) > 240:
        cut = first[:240]
        first = (cut[:cut.rfind(". ") + 1] if ". " in cut else cut.rstrip()).strip()
    summary = "[reference generation] " + (first or "Reference-based shot.")
    lines: list[str] = []
    for sub in subjects:
        if sub.get("pictures"):
            lines.append(f"<Subject {sub['number']}> (appears in {appears(sub['number'])}): fully_preserved - "
                         "identity, hair, clothing and accessories are kept exactly as in the reference pictures.")
        else:
            lines.append(f"<Subject {sub['number']}> (appears in {appears(sub['number'])}): described - identity, "
                         "hair, clothing and accessories follow the written description.")
    if not lines:
        lines.append("No recurring subjects; places and objects follow their reference pictures.")
    return (prefix + "\n\nsummary: " + summary + "\n\nretention_analysis:\n" + "\n".join(lines) +
            "\n\ndetailed_description:\n" + body + "\n\noverall_soundscape: " + sound +
            "\n\nnon_diegetic_music: " + music)


def _cast_ref_item(ent: dict, fv_file: str) -> dict:
    item: dict = {"file": fv_file}
    cast_id = str(ent.get("cast_id") or "")
    if not cast_id:
        return item
    if ent.get("kind") == "item":
        item["cast"] = {"id": cast_id, "prop": True}
    elif ent.get("kind") in ("place", "faction"):
        item["cast"] = {"id": cast_id, "setting": True}
    else:
        item["cast"] = {"id": cast_id}
    return item


def build_shot_jobs(run_id: str, plan: dict, shots: list[dict], quality: str,
                    default_aspect: str) -> tuple[list[dict], bool]:
    """把分镜和已确认参考图变成 FreeVideo 任务，返回 (jobs, 参考图缓存是否有更新)。"""
    entities = [e for e in plan.get("entities") or [] if isinstance(e, dict) and e.get("name")]
    by_name = {e["name"]: e for e in entities}
    seeds = int(time.time()) % 100000000
    jobs: list[dict] = []
    plan_title = str(plan.get("title") or "快速生成")
    changed = False
    for i, shot in enumerate(shots):
        prompt = _to_text(shot.get("prompt")) or _fallback_prompt("")
        aspect = shot.get("aspect") if shot.get("aspect") in ASPECTS else default_aspect
        cast_names = [str(n) for n in (shot.get("cast") or []) if str(n) in by_name]
        if not cast_names:
            cast_names = [e["name"] for e in entities if e["name"].lower() in prompt.lower()]
        picked: list[tuple[dict, list[dict]]] = []
        seen: set[str] = set()
        for name in cast_names:
            ent = by_name.get(name)
            if not ent or name in seen:
                continue
            seen.add(name)
            refs = [r for r in (ent.get("refs") or []) if isinstance(r, dict) and r.get("confirmed")
                    and _ref_path(r.get("file")) is not None]
            if not refs:
                continue
            refs.sort(key=lambda r: (REF_PRIORITY.get(r.get("label"), 9), str(r.get("created_at") or "")))
            limit = MAX_REFS_PER_SUBJECT if ent.get("kind") == "character" else 1
            picked.append((ent, refs[:limit]))
        picked.sort(key=lambda pair: 0 if pair[0].get("kind") == "character" else 1)
        references: list[dict] = []
        subjects: list[dict] = []
        places: list[dict] = []
        for ent, refs in picked:
            if len(references) >= MAX_REFERENCES:
                break
            counted = 0
            for ref in refs:
                if len(references) >= MAX_REFERENCES:
                    break
                fv_file = str(ref.get("fv_file") or "")
                if not fv_file:
                    path = _ref_path(ref.get("file"))
                    if path is None:
                        continue
                    try:
                        media = freevideo.media_upload(path.name, path.read_bytes())
                    except VideoError as exc:
                        raise VideoError(f"上传参考图失败（{ent.get('name')}）：{exc}") from exc
                    fv_file = str(media.get("file") or "")
                    if not fv_file:
                        continue
                    ref["fv_file"] = fv_file
                    changed = True
                references.append(_cast_ref_item(ent, fv_file))
                counted += 1
            if not counted:
                continue
            pic_to = len(references)
            pic_from = pic_to - counted + 1
            if ent.get("kind") == "character":
                subjects.append({"number": len(subjects) + 1, "name": ent["name"],
                                 "description": _entity_visual(ent), "pictures": list(range(pic_from, pic_to + 1))})
            else:
                places.append({"name": ent["name"], "description": _entity_visual(ent), "kind": ent.get("kind"),
                               "picture": pic_from})
        job: dict = {
            "ref": f"s{i + 1}",
            "kind": "generate",
            "prompt": _ref2va_prompt(prompt, subjects, places) if references else prompt,
            "seconds": _clamp(shot.get("seconds"), 1.625, 30.0),
            "aspect": aspect,
            "quality": quality if quality in ("light", "medium", "high", "max", "fast") else "light",
            "seed": seeds + i,
            "label": f"{plan_title[:24]} 镜头{i + 1}"[:120],
            "metadata": {"source": "zhujuan-quick", "run_id": run_id, "shot": i + 1},
            "release_gpu_after": False,
        }
        if references:
            job["media"] = {"references": references}
        jobs.append(job)
    return jobs, changed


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
    plan = _load_plan(row)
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
            missing = missing_character_refs(plan)
            if missing:
                raise VideoError("以下角色还没有确认的参考图：" + "、".join(missing))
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

            save_progress(stage="preparing", message="上传参考图并准备提示词", fraction=0.0)
            jobs, refs_changed = build_shot_jobs(run_id, plan, shots, quality, default_aspect)
            if refs_changed:
                _update_run(run_id, plan=plan)
            ref_count = sum(len((j.get("media") or {}).get("references") or []) for j in jobs)
            _append_log(run_id, log_lines, f"已为 {len(jobs)} 个镜头绑定参考图（共 {ref_count} 张）")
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
    missing = missing_character_refs(_load_plan(row))
    if missing:
        raise ValueError("先给这些角色确定参考图（上传或生成后点确认）再生成视频：" + "、".join(missing))
    if _ref_busy(run_id):
        raise ValueError("参考图还在生成中，等它结束或先取消再生成视频")
    from . import film
    if film.has_planning():
        raise ValueError("有长片正在规划分镜，等它结束再生成视频")
    with QUICK_LOCK:
        if run_id in QUICK_RUNNING:
            raise ValueError("这个任务正在生成视频")
        QUICK_RUNNING.add(run_id)
        QUICK_CANCEL.discard(run_id)
    release = True if release_after is None else bool(release_after)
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
