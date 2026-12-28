"""长片模式（30 分钟级）：故事 → 章节大纲 → 逐章分镜 → 逐章出片 → 分层合成。

复用快速生成的实体/参考图/ref2va 逻辑；数据仍存在 quick_runs（kind='film'），
plan_json 带 chapters 大纲，shots_json 是带 chapter 编号的扁平镜头列表。
"""
from __future__ import annotations

import json
import math
import random
import re
import threading
import time
import uuid
from datetime import datetime

from . import config, freevideo, inference, model_manager, quick, video_runner
from .freevideo import VideoError

FILM_LOCK = threading.RLock()
FILM_PLANNING: set[str] = set()
FILM_PLAN_CANCEL: set[str] = set()
FILM_RUNNING: set[str] = set()
FILM_CANCEL: set[str] = set()

DEFAULT_TARGET_SECONDS = 1800
CHAPTER_SECONDS_MIN = 60
CHAPTER_SECONDS_MAX = 180
MIN_TARGET_SECONDS = 60
CHAPTER_SHOT_SECONDS_MIN = 3.0
CHAPTER_SHOT_SECONDS_MAX = 30.0
MAX_SHOTS_PER_BATCH = 200


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def film_config() -> dict:
    v = quick._video_cfg()
    default = _int(v.get("film_seconds"), DEFAULT_TARGET_SECONDS)
    max_seconds = _int(v.get("film_max_seconds"), DEFAULT_TARGET_SECONDS)
    if default < MIN_TARGET_SECONDS:
        default = DEFAULT_TARGET_SECONDS
    if max_seconds < default:
        max_seconds = default
    if default > max_seconds:
        default = max_seconds
    chapter = max(CHAPTER_SECONDS_MIN, min(CHAPTER_SECONDS_MAX, _int(v.get("chapter_seconds"), 120)))
    return {
        "default_seconds": default,
        "max_seconds": max_seconds,
        "chapter_seconds": chapter,
        "chapter_min_seconds": CHAPTER_SECONDS_MIN,
        "chapter_max_seconds": CHAPTER_SECONDS_MAX,
        "min_target_seconds": MIN_TARGET_SECONDS,
    }


def _fit_target(value) -> tuple[int, int, int]:
    cfg = film_config()
    try:
        n = int(float(value)) if value is not None else cfg["default_seconds"]
    except (TypeError, ValueError):
        n = cfg["default_seconds"]
    n = max(MIN_TARGET_SECONDS, min(cfg["max_seconds"], n))
    # 章数：每章 60–180 秒
    chapter = cfg["chapter_seconds"]
    count = max(1, int(n / chapter + 0.5))
    count = max(count, int(math.ceil(n / CHAPTER_SECONDS_MAX)))
    count = min(count, max(1, int(math.floor(n / CHAPTER_SECONDS_MIN)))) if n > CHAPTER_SECONDS_MIN else 1
    per = round(n / count, 1)
    return n, count, per


def has_planning() -> bool:
    with FILM_LOCK:
        return bool(FILM_PLANNING)


def is_busy(run_id: str) -> bool:
    with FILM_LOCK:
        return run_id in FILM_PLANNING or run_id in FILM_RUNNING


def _log(run_id: str, log_lines: list[str], message: str) -> str:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    log_lines.append(line)
    text = "\n".join(log_lines)[-8000:]
    quick._update_run(run_id, log=text)
    return text


def _save(run_id: str, mutate, **fields):
    """在 PLAN_LOCK 下读-改-写 plan_json/shots_json，并附加 progress/log 等字段。"""
    with quick.PLAN_LOCK:
        row = quick._get_row(run_id)
        if not row:
            return None
        plan = quick._load_plan(row)
        try:
            shots = json.loads(row.get("shots_json") or "[]") or []
        except ValueError:
            shots = []
        if not isinstance(shots, list):
            shots = []
        mutate(plan, shots)
        updates = {"plan": plan, "shots": shots}
        updates.update(fields)
        quick._update_run(run_id, **updates)
        return plan, shots


# ---------------------------------------------------------------- 章节大纲
def _outline_messages(story: str, title: str, target_seconds: int, chapter_count: int,
                      per_chapter: float, aspect_default: str) -> list[dict]:
    system = (
        "你是一位长片总编剧兼导演。把用户的故事规划成一部时长约 "
        f"{target_seconds} 秒（{chapter_count} 章，每章约 {per_chapter} 秒）的长片。"
        "只输出一个严格 JSON 对象，不要任何解释或 Markdown。\n"
        "JSON 结构：\n"
        "{\n"
        '  "title": "简短中文片名",\n'
        '  "synopsis": "全片一句话梗概",\n'
        '  "entities": [{"name": "名字", "kind": "character|place|item|faction", "card": '
        '{"appearance": "外貌/外观", "personality": "性格/氛围", "speech": "说话方式", "goal": "目标", '
        '"fear": "恐惧", "secret": "秘密", "bottom": "底线"}, '
        '"visual_prompt": "English visual description of how this entity looks"}],\n'
        '  "relations": [{"from": "实体A", "to": "实体B", "kind": "关系", "note": "简短说明"}],\n'
        '  "chapters": [{"index": 1, "title": "章节中文小标题", "summary": "本章剧情要点（谁出场、发生什么、结尾落在哪）"}]\n'
        "}\n"
        "要求：\n"
        "1. entities 4–10 个，至少 1 个主要 character；每个实体都要有英文 visual_prompt（人物写清年龄感、性别、脸型、发型发色、体型、服装与配饰，不要文字/水印）。"
        "后续每章分镜和参考图都会复用这些实体，名字不要改。\n"
        f"2. chapters 恰好 {chapter_count} 章，index 从 1 递增；按时间顺序把故事铺满全片，"
        "每章 summary 写清这一章的场景、出场实体和情节推进，章与章首尾相接、不要重复。\n"
        "3. 全部中文内容用中文写，visual_prompt 用英文写；不要编造与故事无关的设定。"
    )
    user = f"故事：\n{story.strip()[:6000]}"
    if (title or "").strip():
        user += f"\n\n期望片名：{title.strip()}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _normalize_chapters(raw_chapters, chapter_count: int, per_chapter: float) -> list[dict]:
    out: list[dict] = []
    items = raw_chapters if isinstance(raw_chapters, list) else []
    for i in range(chapter_count):
        raw = items[i] if i < len(items) and isinstance(items[i], dict) else {}
        title = quick._to_text(raw.get("title") or raw.get("name"))[:60] or f"第{i + 1}章"
        summary = quick._to_text(raw.get("summary") or raw.get("description") or raw.get("note"))[:800]
        out.append({
            "index": i + 1,
            "title": title,
            "summary": summary,
            "target_seconds": per_chapter,
            "shots_planned": False,
        })
    return out


# ---------------------------------------------------------------- 单章分镜
def _chapter_messages(story: str, plan: dict, chapter: dict, prev_shot: str, aspect_default: str) -> list[dict]:
    entities = plan.get("entities") or []
    lines = []
    for e in entities:
        if not isinstance(e, dict):
            continue
        desc = quick._entity_visual(e)[:160]
        lines.append(f"- {e.get('name')}（{e.get('kind')}）" + (f"：{desc}" if desc else ""))
    entity_text = "\n".join(lines) or "（无）"
    chapters = plan.get("chapters") or []
    outline = "\n".join(
        f"{c.get('index')}. {c.get('title')}：{str(c.get('summary') or '')[:160]}" for c in chapters
        if isinstance(c, dict)
    )
    prev_text = (prev_shot or "").strip()
    if len(prev_text) > 700:
        prev_text = prev_text[:700] + "…"
    target = float(chapter.get("target_seconds") or 120.0)
    system = (
        "你是一位长片分镜导演。为下面这一章写拍摄分镜，只输出一个严格 JSON 对象，不要任何解释或 Markdown。\n"
        "JSON 结构：\n"
        '{"shots": [{"index": 1, "title": "镜头中文小标题", "prompt": "英文视频提示词", "seconds": 12, "aspect": "'
        + aspect_default + '", "cast": ["出场实体名字"]}]}\n'
        "要求：\n"
        f"1. 本章目标时长约 {target:.0f} 秒：写 3–8 个镜头，每个镜头 seconds 取 4–30 秒，所有镜头时长之和尽量接近目标时长。\n"
        "2. 每个镜头 prompt 必须是英文 FreeVideo H3 提示词：\n"
        "   integrated_multimodal_description: [Shot 1] 写清风格、构图、光线、人物动作与环境细节；"
        "人物用实体 name 原样称呼（系统会替换成 <Subject N> 并绑定参考图），不要编造新名字；"
        "对白写成 角色名 (S1) says: <d>[Chinese] 台词</d>，不要把台词放进普通引号。\n"
        "   （空行）overall_soundscape: 英文环境音描述。\n"
        "   （空行）non_diegetic_music: 英文配乐描述。\n"
        "3. cast 写这一镜出场的实体 name 列表（必须与实体表完全一致）；aspect 用 \"" + aspect_default + "\" 或 \"9:16\"。\n"
        "4. 不要重复其他章节内容；本章开头承接上一章结尾，结尾给下一章留钩子。中文标题用中文，prompt 用英文。"
    )
    user_parts = [
        f"全片：{plan.get('title') or ''}\n梗概：{plan.get('synopsis') or ''}",
        f"实体表：\n{entity_text}",
        f"章节大纲：\n{outline}",
        f"当前章节：第{chapter.get('index')}章《{chapter.get('title')}》\n本章要点：{chapter.get('summary') or ''}\n目标时长：{target:.0f} 秒",
    ]
    if prev_text:
        user_parts.append(f"上一章最后一镜的提示词（用于衔接，不要照抄）：\n{prev_text}")
    if (story or "").strip():
        user_parts.append(f"原始故事（节选）：\n{story.strip()[:3000]}")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]


def _normalize_chapter_shots(raw, story: str, names: list[str], aspect_default: str,
                             chapter_idx: int, target_seconds: float) -> list[dict]:
    items = raw.get("shots") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise ValueError("模型没有给出本章镜头")
    usable = [it for it in items if isinstance(it, dict)
              and str(it.get("prompt") or it.get("description") or "").strip()]
    if not usable:
        raise ValueError("模型给出的本章镜头没有提示词")
    shots = quick.normalize_shots(usable, story, 0, aspect_default, names, limit=16)
    for s in shots:
        if not s.get("cast"):
            low = s["prompt"].lower()
            s["cast"] = [n for n in names if n.lower() in low]
        s["chapter"] = chapter_idx
    # 时长向章节目标靠拢（只在偏离较大时缩放，单镜限制在 3–30 秒）
    total = sum(float(s.get("seconds") or 0) for s in shots)
    if total > 0:
        ratio = float(target_seconds) / total
        if ratio > 1.35 or ratio < 0.7:
            for s in shots:
                s["seconds"] = round(max(CHAPTER_SHOT_SECONDS_MIN,
                                         min(CHAPTER_SHOT_SECONDS_MAX, float(s["seconds"]) * ratio)), 2)
    return shots


def _reindex_shots(shots: list[dict], chapter_count: int) -> list[dict]:
    ordered: list[dict] = []
    for ci in range(1, chapter_count + 1):
        ordered.extend(s for s in shots if isinstance(s, dict) and _int(s.get("chapter"), 1) == ci)
    ordered.extend(s for s in shots if isinstance(s, dict) and not 1 <= _int(s.get("chapter"), 1) <= chapter_count)
    out: list[dict] = []
    for i, s in enumerate(ordered, 1):
        s = dict(s)
        s["index"] = i
        s["chapter"] = max(1, min(chapter_count, _int(s.get("chapter"), 1)))
        out.append(s)
    return out


def _chat_json(messages: list[dict], max_tokens: int = 4000) -> dict:
    result = inference.raw_chat(messages, temperature=0.5, max_tokens=max_tokens, timeout=600)
    text = ((result.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    try:
        return quick.parse_json_payload(text)
    except ValueError as exc:
        snippet = (text or "").strip().replace("\n", " ")[:160]
        raise ValueError(f"{exc}：{snippet}") from None


# ---------------------------------------------------------------- 异步规划线程
def create_film_run(story: str, title: str, target_seconds=None, profile: str | None = None,
                    context: int | None = None) -> dict:
    story = (story or "").strip()
    if not story:
        raise ValueError("先写点故事")
    with quick.QUICK_LOCK:
        if quick.QUICK_RUNNING:
            raise ValueError("有视频正在生成，等它结束再规划长片")
    if has_planning():
        raise ValueError("已有长片在规划分镜，稍后再试")
    target, count, per = _fit_target(target_seconds)
    run_id = uuid.uuid4().hex[:12]
    plan = {
        "title": (title or "").strip()[:80] or "未命名长片",
        "synopsis": "",
        "entities": [],
        "relations": [],
        "chapters": _normalize_chapters([], count, per),
        "target_seconds": target,
        "chapter_seconds": per,
        "outline_done": False,
        "plan_error": "",
    }
    t = quick.db.now()
    with quick.db.connect() as conn:
        conn.execute(
            "INSERT INTO quick_runs(id, title, story, status, kind, plan_json, shots_json, progress_json, log, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, plan["title"], story, "planning", "film",
             json.dumps(plan, ensure_ascii=False), "[]",
             json.dumps({"stage": "planning", "message": "准备规划长片大纲", "fraction": 0.0}, ensure_ascii=False),
             "", t, t),
        )
    _start_planning(run_id, profile, context)
    return quick.get_run(run_id)


def resume_plan(run_id: str, profile: str | None = None, context: int | None = None) -> dict:
    row = quick._get_row(run_id)
    if not row:
        raise KeyError(run_id)
    if (row.get("kind") or "quick") != "film":
        raise ValueError("这不是长片记录")
    with quick.QUICK_LOCK:
        if run_id in quick.QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能规划分镜")
        if quick.QUICK_RUNNING:
            raise ValueError("有视频正在生成，等它结束再规划长片")
    with FILM_LOCK:
        if run_id in FILM_PLANNING:
            raise ValueError("这个长片正在规划中")
    with FILM_LOCK:
        if FILM_PLANNING:
            raise ValueError("已有其他长片在规划分镜，稍后再试")
    quick._update_run(run_id, status="planning", error="", progress={
        "stage": "planning", "message": "继续规划长片分镜", "fraction": 0.0,
    })
    _start_planning(run_id, profile, context)
    return quick.get_run(run_id)


def _start_planning(run_id: str, profile: str | None, context: int | None) -> None:
    with FILM_LOCK:
        if run_id in FILM_PLANNING:
            return
        FILM_PLANNING.add(run_id)
        FILM_PLAN_CANCEL.discard(run_id)
    threading.Thread(target=_plan_film, args=(run_id, profile, context),
                     daemon=True, name=f"zj-film-plan-{run_id[:6]}").start()


def _planning_cancelled(run_id: str) -> bool:
    with FILM_LOCK:
        return run_id in FILM_PLAN_CANCEL


def _plan_film(run_id: str, profile: str | None, context: int | None) -> None:
    log_lines: list[str] = []
    try:
        row = quick._get_row(run_id)
        if not row:
            return
        try:
            log_lines = (row.get("log") or "").splitlines()[-100:] if row.get("log") else []
        except Exception:  # noqa: BLE001
            log_lines = []
        plan = quick._load_plan(row)
        story = row.get("story") or ""
        vcfg = quick._video_cfg()
        aspect_default = vcfg.get("aspect") if vcfg.get("aspect") in quick.ASPECTS else "16:9"
        target = _int(plan.get("target_seconds"), DEFAULT_TARGET_SECONDS)
        chapters = plan.get("chapters") or []
        if not chapters:
            _, count, per = _fit_target(target)
            chapters = _normalize_chapters([], count, per)
            plan["chapters"] = chapters
        chapter_count = len(chapters)
        per_chapter = round(target / chapter_count, 1) if chapter_count else 120.0
        if not plan.get("outline_done"):
            _update_progress(run_id, "planning", "启动文本模型，准备长片大纲", 0.0)
            _log(run_id, log_lines, "开始规划长片：先出实体与章节大纲")

        target_model, ctx = quick._choose_text(profile, context)
        loaded = model_manager.ensure_text(target_model, ctx)
        if not loaded.get("ok"):
            raise RuntimeError(loaded.get("error") or "文本模型启动失败")
        if _planning_cancelled(run_id):
            return

        # 阶段 A：实体 + 章节大纲
        if not plan.get("outline_done"):
            _update_progress(run_id, "planning", "生成实体设定与章节大纲", 0.03)
            messages = _outline_messages(story, row.get("title") or "", target, chapter_count,
                                         per_chapter, aspect_default)
            data = _chat_with_retry(messages, 4000)
            entities = quick.normalize_entities(data.get("entities"))
            relations = quick.normalize_relations(data.get("relations"), entities)
            raw_chapters = data.get("chapters")
            new_chapters = _normalize_chapters(raw_chapters, chapter_count, per_chapter)
            plan_title = quick._to_text(data.get("title"))[:80] or row.get("title") or "未命名长片"
            synopsis = quick._to_text(data.get("synopsis"))[:500]

            def apply_outline(p: dict, _shots: list) -> None:
                p["title"] = plan_title
                p["synopsis"] = synopsis
                p["entities"] = entities
                p["relations"] = relations
                p["chapters"] = new_chapters
                p["target_seconds"] = target
                p["chapter_seconds"] = per_chapter
                p["outline_done"] = True
                p["plan_error"] = ""

            saved = _save(run_id, apply_outline, title=plan_title,
                          progress=_progress("planning", "章节大纲完成，开始逐章写分镜", 0.08))
            if not saved:
                return
            plan, _ = saved
            chapters = plan["chapters"]
            _log(run_id, log_lines,
                 f"大纲完成：{len(entities)} 个实体，{len(chapters)} 章，目标 {target} 秒")
            row = quick._get_row(run_id)
            if not row:
                return

        # 阶段 B：逐章分镜（逐章落库，失败可续写）
        names = [e["name"] for e in plan.get("entities") or [] if isinstance(e, dict) and e.get("name")]
        done = sum(1 for c in chapters if c.get("shots_planned"))
        total = len(chapters)
        for pos, chapter in enumerate(chapters):
            if _planning_cancelled(run_id):
                return
            if chapter.get("shots_planned"):
                continue
            idx = _int(chapter.get("index"), pos + 1)
            frac = 0.08 + 0.9 * (done / max(1, total)) if total else 0.5
            _update_progress(run_id, "planning", f"第 {idx}/{total} 章《{chapter.get('title')}》分镜规划中", frac)
            row = quick._get_row(run_id)
            if not row:
                return
            plan = quick._load_plan(row)
            try:
                shots = json.loads(row.get("shots_json") or "[]") or []
            except ValueError:
                shots = []
            prev_shot = ""
            for s in reversed(shots):
                if isinstance(s, dict) and _int(s.get("chapter"), 1) < idx and s.get("prompt"):
                    prev_shot = str(s.get("prompt") or "")
                    break
            messages = _chapter_messages(story, plan, chapter, prev_shot, aspect_default)
            error_text = ""
            chapter_shots: list[dict] = []
            for attempt in range(2):
                try:
                    raw = _chat_with_retry(messages, 4000)
                    chapter_shots = _normalize_chapter_shots(
                        raw, story, names, aspect_default, idx,
                        float(chapter.get("target_seconds") or per_chapter),
                    )
                    error_text = ""
                    break
                except Exception as exc:  # noqa: BLE001
                    error_text = str(exc)
            if _planning_cancelled(run_id):
                return

            def apply_chapter(p: dict, all_shots: list, _idx=idx, _chapter_shots=chapter_shots,
                              _error=error_text) -> None:
                chs = p.get("chapters") or []
                target_ch = next((c for c in chs if _int(c.get("index"), 0) == _idx), None)
                kept = [s for s in all_shots if isinstance(s, dict)]
                if _chapter_shots:
                    kept = [s for s in kept if _int(s.get("chapter"), 1) != _idx] + _chapter_shots
                    all_shots[:] = _reindex_shots(kept, len(chs))
                    if target_ch is not None:
                        target_ch["shots_planned"] = True
                        target_ch["shot_count"] = len(_chapter_shots)
                        target_ch["error"] = ""
                else:
                    all_shots[:] = _reindex_shots(kept, len(chs))
                    if target_ch is not None:
                        target_ch["error"] = _error or "分镜生成失败"

            done += 1 if chapter_shots else 0
            frac = 0.08 + 0.9 * (done / max(1, total)) if total else 0.9
            msg = (f"第 {idx}/{total} 章完成：{len(chapter_shots)} 个镜头" if chapter_shots
                   else f"第 {idx}/{total} 章分镜失败：{error_text[:120]}")
            saved = _save(run_id, apply_chapter,
                          progress=_progress("planning", msg, min(0.98, frac)))
            if saved:
                plan, shots_now = saved
                chapters = plan.get("chapters") or chapters
            _log(run_id, log_lines, msg)

        # 收尾
        row = quick._get_row(run_id)
        if not row:
            return
        plan = quick._load_plan(row)
        try:
            shots = json.loads(row.get("shots_json") or "[]") or []
        except ValueError:
            shots = []
        plan_error = ""
        unplanned = [c.get("title") or f"第{c.get('index')}章" for c in plan.get("chapters") or []
                     if isinstance(c, dict) and not c.get("shots_planned")]
        if unplanned:
            plan_error = f"{len(unplanned)} 章分镜未生成：{'、'.join(unplanned[:5])}，可点「继续规划」续写"
        final = _save(run_id, lambda p, _s: p.update({"plan_error": plan_error}))
        plan, shots = final if final else (plan, shots)
        if shots and not plan_error:
            status = "planned"
            message = f"长片计划完成：{len(plan.get('chapters') or [])} 章 {len(shots)} 镜，约 {int(round(sum(float(s.get('seconds') or 0) for s in shots)))} 秒"
            progress = _progress("planned", message, 1.0)
            quick._update_run(run_id, status=status, error="", progress=progress)
            _log(run_id, log_lines, message)
        elif shots and plan_error:
            progress = _progress("planned", plan_error, 1.0)
            quick._update_run(run_id, status="planned", error="", progress=progress)
            _log(run_id, log_lines, plan_error)
        else:
            err = plan_error or "长片分镜规划失败"
            progress = _progress("error", err, 1.0)
            quick._update_run(run_id, status="error", error=err, progress=progress)
            _log(run_id, log_lines, f"规划失败：{err}")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        try:
            _update_progress(run_id, "error", f"规划失败：{msg}", 1.0)
            quick._update_run(run_id, status="error", error=msg)
            _log(run_id, log_lines, f"规划异常：{msg}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        with FILM_LOCK:
            FILM_PLANNING.discard(run_id)
            FILM_PLAN_CANCEL.discard(run_id)


def _progress(stage: str, message: str, fraction: float) -> dict:
    return {"stage": stage, "message": message, "fraction": round(max(0.0, min(1.0, fraction)), 4)}


def _update_progress(run_id: str, stage: str, message: str, fraction: float) -> None:
    quick._update_run(run_id, progress=_progress(stage, message, fraction))


def _chat_with_retry(messages: list[dict], max_tokens: int) -> dict:
    last_err: Exception | None = None
    for attempt in range(2):
        payload = messages
        if attempt == 1:
            payload = messages + [{
                "role": "user",
                "content": "上一次输出无法解析为 JSON。请只输出严格 JSON 对象，不要任何其他文字。",
            }]
        try:
            return _chat_json(payload, max_tokens)
        except ValueError as exc:
            last_err = exc
    raise ValueError(last_err or "模型输出不是有效 JSON")


# ---------------------------------------------------------------- 编辑保存
def save_film_edits(run_id: str, payload: dict) -> dict:
    with quick.QUICK_LOCK:
        if run_id in quick.QUICK_RUNNING:
            raise ValueError("正在生成视频，暂时不能改分镜")
    with FILM_LOCK:
        if run_id in FILM_PLANNING:
            raise ValueError("正在规划分镜，暂时不能编辑")
    aspect_default = quick._video_cfg().get("aspect") or "16:9"
    if aspect_default not in quick.ASPECTS:
        aspect_default = "16:9"
    with quick.PLAN_LOCK:
        row = quick._get_row(run_id)
        if not row:
            raise KeyError(run_id)
        old_plan = quick._load_plan(row)
        try:
            old_shots = json.loads(row.get("shots_json") or "[]") or []
        except ValueError:
            old_shots = []
        old_chapters = [c for c in (old_plan.get("chapters") or []) if isinstance(c, dict)]
        if not old_chapters:
            old_chapters = [{"index": 1, "title": "第1章", "summary": "", "target_seconds": 120,
                             "shots_planned": False}]
        plan = dict(old_plan)
        plan["entities"] = list(old_plan.get("entities") or [])
        plan["relations"] = list(old_plan.get("relations") or [])
        plan["chapters"] = [dict(c) for c in old_chapters]
        if isinstance(payload.get("plan"), dict):
            raw = payload["plan"]
            title = quick._to_text(raw.get("title")) or row["title"]
            entities = quick.normalize_entities(raw.get("entities"), run_id=run_id,
                                                existing=old_plan.get("entities") or [])
            relations = quick.normalize_relations(raw.get("relations"), entities)
            plan["title"] = title[:80]
            plan["synopsis"] = quick._to_text(raw.get("synopsis"))[:500]
            plan["entities"] = entities
            plan["relations"] = relations
            if isinstance(raw.get("chapters"), list) and raw["chapters"]:
                raw_chs = [c for c in raw["chapters"] if isinstance(c, dict)]
                new_chs: list[dict] = []
                for i, c in enumerate(raw_chs, 1):
                    old = next((o for o in old_chapters if _int(o.get("index"), 0) == i), {})
                    target_seconds = c.get("target_seconds", old.get("target_seconds", 120))
                    try:
                        ts = float(target_seconds)
                    except (TypeError, ValueError):
                        ts = 120.0
                    ts = round(max(CHAPTER_SECONDS_MIN, min(CHAPTER_SECONDS_MAX, ts)), 1)
                    new_chs.append({
                        "index": i,
                        "title": quick._to_text(c.get("title"))[:60] or f"第{i}章",
                        "summary": quick._to_text(c.get("summary"))[:800],
                        "target_seconds": ts,
                        "shots_planned": bool(c.get("shots_planned", old.get("shots_planned"))),
                        "shot_count": _int(c.get("shot_count", old.get("shot_count", 0)), 0),
                    })
                    if c.get("error"):
                        new_chs[-1]["error"] = str(c.get("error"))[:300]
                plan["chapters"] = new_chs
                plan["outline_done"] = True
                if "target_seconds" in raw:
                    try:
                        plan["target_seconds"] = int(float(raw["target_seconds"]))
                    except (TypeError, ValueError):
                        pass
                per = plan.get("target_seconds", 0) / len(new_chs) if plan.get("target_seconds") else None
                if per:
                    plan["chapter_seconds"] = round(per, 1)

        if isinstance(payload.get("shots"), list) and [it for it in payload["shots"] if isinstance(it, dict)]:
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
            names = [e["name"] for e in plan["entities"] if isinstance(e, dict) and e.get("name")]
            valid_src = [it for it in payload["shots"] if isinstance(it, dict)
                         and str(it.get("prompt") or "").strip()]
            if not valid_src:
                shots = [dict(s) for s in old_shots if isinstance(s, dict)]
                quick._update_run(run_id, plan=plan, shots=shots, title=plan.get("title") or row["title"])
                return quick.get_run(run_id)
            shots = quick.normalize_shots(raw_shots, row["story"], 0, aspect_default, names, limit=2000)
            # normalize_shots 会丢掉未知字段，按成功项（有 prompt 的）重新对齐章节编号
            chapter_count = max(1, len(plan["chapters"]))
            old_sig: dict[tuple, dict] = {}
            for s in old_shots:
                if isinstance(s, dict):
                    sig = (_int(s.get("chapter"), 1), str(s.get("title") or ""), str(s.get("prompt") or ""),
                           round(float(s.get("seconds") or 0), 2))
                    old_sig[sig] = s
            for i, shot in enumerate(shots):
                src = valid_src[i] if i < len(valid_src) else {}
                ch = max(1, min(chapter_count, _int(src.get("chapter"), 1)))
                shot["chapter"] = ch
                sig = (ch, shot["title"], shot["prompt"], round(float(shot["seconds"]), 2))
                prev = old_sig.get(sig)
                if prev:
                    for k in ("job_id", "status", "library_id", "error", "fv_current"):
                        if k in prev:
                            shot[k] = prev[k]
            shots = _reindex_shots(shots, chapter_count)
            # 按实际镜头更新章节 planned 状态（只对本次提交涉及的章节）
            counts: dict[int, int] = {}
            for s in shots:
                counts[s["chapter"]] = counts.get(s["chapter"], 0) + 1
            for ch in plan["chapters"]:
                ci = _int(ch.get("index"), 0)
                ch["shot_count"] = counts.get(ci, 0)
                ch["shots_planned"] = bool(counts.get(ci, 0))
                if ch["shots_planned"]:
                    ch.pop("error", None)
        else:
            shots = [dict(s) for s in old_shots if isinstance(s, dict)]
            chapter_count = max(1, len(plan["chapters"]))
            for s in shots:
                s["chapter"] = max(1, min(chapter_count, _int(s.get("chapter"), 1)))
            shots = _reindex_shots(shots, chapter_count)
        quick._update_run(run_id, plan=plan, shots=shots, title=plan.get("title") or row["title"])
    return quick.get_run(run_id)


# ---------------------------------------------------------------- 取消 / 删除清理
def cancel_run(run_id: str) -> None:
    with FILM_LOCK:
        if run_id in FILM_PLANNING:
            FILM_PLAN_CANCEL.add(run_id)
        if run_id in FILM_RUNNING:
            FILM_CANCEL.add(run_id)
    row = quick._get_row(run_id)
    if not row:
        return
    try:
        progress = json.loads(row.get("progress_json") or "{}") or {}
    except ValueError:
        progress = {}
    seen: set[str] = set()
    for key in ("final_id", "job_ids", "chapter_final_ids", "active_ids"):
        value = progress.get(key)
        if isinstance(value, str):
            value = [value]
        for jid in value or []:
            if isinstance(jid, str) and jid and jid not in seen:
                seen.add(jid)
                video_runner.cancel_job(jid)
    for job in progress.get("jobs") or []:
        jid = job.get("id") if isinstance(job, dict) else None
        if jid and jid not in seen:
            seen.add(jid)
            video_runner.cancel_job(jid)


def reconcile_stale() -> None:
    """后端重启后，停在 planning/generating 的长片标成错误（可继续规划 / 断点续跑）。"""
    with FILM_LOCK:
        planning = set(FILM_PLANNING)
        running = set(FILM_RUNNING)
    with quick.db.connect() as conn:
        rows = conn.execute(
            "SELECT id FROM quick_runs WHERE kind='film' AND status IN ('planning','generating')").fetchall()
        for r in rows:
            if r["id"] in planning or r["id"] in running or r["id"] in quick.QUICK_RUNNING:
                continue
            status = conn.execute("SELECT status FROM quick_runs WHERE id=?", (r["id"],)).fetchone()["status"]
            if status == "planning":
                conn.execute(
                    "UPDATE quick_runs SET status='error', error=?, updated_at=? WHERE id=? AND status='planning'",
                    ("后端重启导致分镜规划中断，可点「继续规划」", quick.db.now(), r["id"]),
                )
            else:
                conn.execute(
                    "UPDATE quick_runs SET status='error', error=?, updated_at=? WHERE id=? AND status='generating'",
                    ("后端重启导致长片生成中断，可点「继续生成」断点续跑", quick.db.now(), r["id"]),
                )


# ---------------------------------------------------------------- 出片线程
def validate_film_ready(run_id: str, row: dict, plan: dict, shots: list[dict]) -> list[int]:
    """生成视频前的校验，返回需要出片的章节编号（按顺序）。"""
    missing = quick.missing_character_refs(plan)
    if missing:
        raise ValueError("先给这些角色确定参考图（上传或生成后点确认）再生成视频：" + "、".join(missing))
    if quick._ref_busy(run_id):
        raise ValueError("参考图还在生成中，等它结束或先取消再生成视频")
    if has_planning():
        raise ValueError("有长片正在规划分镜，等它结束再生成视频")
    with quick.QUICK_LOCK:
        if quick.QUICK_RUNNING:
            raise ValueError("已有视频正在生成")
    with FILM_LOCK:
        if FILM_RUNNING:
            raise ValueError("已有长片正在生成")
    chapters = sorted([c for c in (plan.get("chapters") or []) if isinstance(c, dict)],
                      key=lambda c: _int(c.get("index"), 0)) or [{"index": 1, "title": "第1章"}]
    count = len(chapters)
    by_chapter: dict[int, list[dict]] = {}
    for s in shots:
        if isinstance(s, dict):
            by_chapter.setdefault(max(1, min(count, _int(s.get("chapter"), 1))), []).append(s)
    unplanned = [str(c.get("title") or f"第{c.get('index')}章") for c in chapters
                 if not c.get("shots_planned") and not by_chapter.get(_int(c.get("index"), 0))]
    if unplanned:
        raise ValueError("还有章节没写分镜：" + "、".join(unplanned[:5]) + "，先点「继续规划」")
    return [ci for ci in range(1, count + 1) if by_chapter.get(ci)]


def _is_cancelled(run_id: str) -> bool:
    with FILM_LOCK:
        return run_id in FILM_CANCEL


def start_film_video(run_id: str, release_after: bool | None = None) -> dict:
    row = quick._get_row(run_id)
    if not row:
        raise KeyError(run_id)
    plan = quick._load_plan(row)
    try:
        shots = json.loads(row.get("shots_json") or "[]") or []
    except ValueError:
        shots = []
    validate_film_ready(run_id, row, plan, shots)
    release = True if release_after is None else bool(release_after)
    with FILM_LOCK:
        if run_id in FILM_PLANNING:
            raise ValueError("分镜还在规划中")
        if run_id in FILM_RUNNING or quick.QUICK_RUNNING:
            raise ValueError("已有视频正在生成")
        FILM_RUNNING.add(run_id)
        FILM_CANCEL.discard(run_id)
    with quick.QUICK_LOCK:
        quick.QUICK_RUNNING.add(run_id)
    quick._update_run(run_id, status="generating", error="", progress={
        "stage": "queued", "message": "排队中", "fraction": 0.0, "started_at": _now_text(), "jobs": [],
    }, log="")
    threading.Thread(target=_run_film, args=(run_id, release), daemon=True,
                     name=f"zj-film-{run_id[:6]}").start()
    return quick.get_run(run_id)


def _run_film(run_id: str, release_after: bool) -> None:
    log_lines: list[str] = []

    def log(message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        log_lines.append(line)
        quick._update_run(run_id, log="\n".join(log_lines)[-8000:])

    try:
        row = quick._get_row(run_id)
        if not row:
            return
        _run_film_inner(run_id, row, log)
        if not _is_cancelled(run_id) and (quick._get_row(run_id) or {}).get("status") == "generating":
            # 不以 error 结束却没写 done/error（不应发生）
            quick._update_run(run_id, status="error", error="长片生成异常结束")
    except VideoError as exc:
        log(f"失败：{exc}")
        quick._update_run(run_id, status="error", error=str(exc))
    except Exception as exc:  # noqa: BLE001
        log(f"异常：{exc}")
        quick._update_run(run_id, status="error", error=f"长片生成失败：{exc}")
    finally:
        if release_after:
            try:
                freevideo.release()
                log("已释放视频显存")
            except Exception:  # noqa: BLE001
                pass
        with FILM_LOCK:
            FILM_RUNNING.discard(run_id)
            FILM_CANCEL.discard(run_id)
        with quick.QUICK_LOCK:
            quick.QUICK_RUNNING.discard(run_id)
            quick.QUICK_CANCEL.discard(run_id)


def _warm_fv_files(plan: dict, log) -> bool:
    changed = False
    for ent in plan.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        for ref in ent.get("refs") or []:
            if not isinstance(ref, dict) or not ref.get("confirmed") or ref.get("fv_file"):
                continue
            path = quick._ref_path(ref.get("file"))
            if path is None:
                continue
            media = freevideo.media_upload(path.name, path.read_bytes())
            fv_file = str(media.get("file") or "")
            if fv_file:
                ref["fv_file"] = fv_file
                changed = True
    if changed:
        log("参考图已上传到 FreeVideo")
    return changed


def _lib_of(lib) -> dict | None:
    if isinstance(lib, dict) and lib.get("library_id"):
        return lib
    lid = str(lib or "")
    parts = lid.split("/", 1)
    if len(parts) != 2:
        return None
    return {"library_id": lid, "day": parts[0], "run": parts[1], "video": None}


def _shot_done(shot: dict) -> bool:
    return shot.get("status") == "succeeded" and bool(shot.get("library_id"))


def _film_progress(run_id: str, started_at: str, shots: list[dict], stage: str, message: str,
                   active: list[str]) -> None:
    total = sum(max(1.0, float(s.get("seconds") or 3.0)) for s in shots) or 1.0
    done = 0.0
    for s in shots:
        w = max(1.0, float(s.get("seconds") or 3.0))
        if _shot_done(s):
            done += w
        elif s.get("status") in ("running", "queued", "waiting", "cancelling"):
            done += w * quick._pct(s.get("fraction")) * 0.9
    fraction = 0.95 if stage == "assembling" else min(0.94, 0.94 * done / total)
    quick._update_run(run_id, progress={
        "stage": stage, "message": message, "fraction": round(fraction, 4),
        "started_at": started_at, "active_ids": active,
    })


def _run_film_inner(run_id: str, row: dict, log) -> None:
    plan = quick._load_plan(row)
    started_at = _now_text()
    try:
        shots = [dict(s) for s in (json.loads(row.get("shots_json") or "[]") or []) if isinstance(s, dict)]
    except ValueError:
        shots = []
    chapters = sorted([c for c in (plan.get("chapters") or []) if isinstance(c, dict)],
                      key=lambda c: _int(c.get("index"), 0)) or [{"index": 1, "title": "第1章"}]
    count = len(chapters)
    for s in shots:
        s["chapter"] = max(1, min(count, _int(s.get("chapter"), 1)))

    def save(**fields) -> None:
        quick._update_run(run_id, shots=shots, plan=plan, **fields)

    if _is_cancelled(run_id):
        return

    log("开始生成长片：先卸载文本模型")
    quick._update_run(run_id, status="generating", error="", progress={
        "stage": "stopping_text", "message": "卸载文本模型，让出显存", "fraction": 0.0,
        "started_at": started_at, "jobs": [],
    })
    video_runner.ensure_video_ready(None, None)
    if _is_cancelled(run_id):
        _mark_cancelled(run_id, shots, plan, log)
        return
    quick._update_run(run_id, progress={"stage": "preparing", "message": "上传参考图到 FreeVideo",
                                        "fraction": 0.0, "started_at": started_at})
    if _warm_fv_files(plan, log):
        quick._update_run(run_id, plan=plan)
    if _is_cancelled(run_id):
        _mark_cancelled(run_id, shots, plan, log)
        return

    title = plan.get("title") or row.get("title") or "长片"
    vcfg = quick._video_cfg()
    quality = str(vcfg.get("quality") or "light")
    if quality not in ("light", "medium", "high", "max", "fast"):
        quality = "light"
    aspect = str(vcfg.get("aspect") or "16:9")
    default_aspect = aspect if aspect in quick.ASPECTS else "16:9"

    order = [ci for ci in range(1, count + 1) if any(s["chapter"] == ci for s in shots)]
    for ci in order:
        if _is_cancelled(run_id):
            _mark_cancelled(run_id, shots, plan, log)
            return
        idxs = [i for i, s in enumerate(shots) if s["chapter"] == ci]
        # 上一轮失败/取消的镜头清掉错误，允许重跑
        for i in idxs:
            if shots[i].get("status") in ("failed", "cancelled", "interrupted"):
                shots[i]["status"] = ""
                shots[i].pop("error", None)
                shots[i]["fraction"] = 0.0
        pending = [i for i in idxs if not _shot_done(shots[i])]
        if pending:
            _film_progress(run_id, started_at, shots, "generating", f"第 {ci}/{count} 章镜头准备提交", [])
            ok = _run_film_batch(run_id, started_at, title, quality, default_aspect, plan, shots, save,
                                 pending, ci, count, log)
            if _is_cancelled(run_id):
                _mark_cancelled(run_id, shots, plan, log)
                return
            if not ok:
                failed = next((shots[i] for i in idxs if shots[i].get("status") in ("failed", "cancelled", "interrupted")), {})
                err = failed.get("error") or "镜头生成失败"
                msg = f"第{ci}章镜头生成失败：{err}"
                log(f"失败：{msg}")
                save(status="error", error=msg)
                return
        chapter = next((c for c in plan.get("chapters") or []
                        if isinstance(c, dict) and _int(c.get("index"), 0) == ci), None)
        if chapter is None:
            chapter = {"index": ci, "title": f"第{ci}章"}
            plan.setdefault("chapters", []).append(chapter)
        lib = _lib_of(chapter.get("library_id"))
        if not lib:
            _film_progress(run_id, started_at, shots, "assembling", f"第 {ci} 章合成中", [])
            lib = _assemble_chapter(run_id, started_at, title, shots, idxs, ci, save, log)
            if _is_cancelled(run_id):
                _mark_cancelled(run_id, shots, plan, log)
                return
            if not lib:
                msg = f"第{ci}章合成失败"
                log(f"失败：{msg}")
                save(status="error", error=msg)
                return
            chapter["library_id"] = lib
            chapter["status"] = "done"
            log(f"第 {ci} 章完成：{lib.get('library_id')}")
            save()
    if _is_cancelled(run_id):
        _mark_cancelled(run_id, shots, plan, log)
        return

    chapter_libs: list[str] = []
    for ci in order:
        chapter = next((c for c in plan.get("chapters") or []
                        if isinstance(c, dict) and _int(c.get("index"), 0) == ci), None)
        lib = _lib_of((chapter or {}).get("library_id"))
        if not lib:
            msg = f"第{ci}章没有合成结果"
            log(f"失败：{msg}")
            save(status="error", error=msg)
            return
        chapter_libs.append(str(lib["library_id"]))
    _film_progress(run_id, started_at, shots, "assembling", f"全片合成（{len(chapter_libs)} 章）", [])
    log(f"全片合成：{len(chapter_libs)} 章")
    final_lib = _assemble_final(run_id, title, chapter_libs, log)
    if _is_cancelled(run_id):
        _mark_cancelled(run_id, shots, plan, log)
        return
    if not final_lib:
        msg = "全片合成失败"
        log(f"失败：{msg}")
        save(status="error", error=msg)
        return
    log(f"成片已保存：{final_lib['library_id']}")
    save(status="done", error="", video=final_lib,
         progress={"stage": "done", "message": "生成完成", "fraction": 1.0, "started_at": started_at})


def _mark_cancelled(run_id: str, shots: list[dict], plan: dict, log) -> None:
    for s in shots:
        if s.get("status") in ("running", "queued", "waiting", "cancelling") and s.get("job_id"):
            video_runner.cancel_job(str(s["job_id"]))
            s["status"] = "cancelled"
    log("已取消生成")
    quick._update_run(run_id, status="cancelled", error="已取消", shots=shots, plan=plan,
                      progress={"stage": "cancelled", "message": "已取消", "fraction": 0.0})
    with FILM_LOCK:
        FILM_CANCEL.discard(run_id)


def _run_film_batch(run_id: str, started_at: str, title: str, quality: str, default_aspect: str,
                    plan: dict, shots: list[dict], save, idxs: list[int], chapter: int, count: int, log) -> bool:
    """提交并等待这批镜头；最多 200 个一段，全部成功才返回 True。"""
    ok_all = True
    for chunk in _chunk(idxs, MAX_SHOTS_PER_BATCH):
        if _is_cancelled(run_id):
            return False
        planned = [dict(shots[i]) for i in chunk]
        plan_obj = {"title": title, "entities": plan.get("entities") or []}
        jobs, refs_changed = quick.build_shot_jobs(run_id, plan_obj, planned, quality, default_aspect)
        if refs_changed:
            quick._update_run(run_id, plan=plan)
        for job, pos, i in zip(jobs, planned, chunk):
            job["label"] = f"{title[:16]} 第{chapter}章 镜{pos['index']}"[:120]
            job["metadata"] = {"source": "zhujuan-film", "run_id": run_id, "chapter": chapter, "shot": pos["index"]}
        log(f"提交第 {chapter} 章 {len(jobs)} 个镜头（{len(planned)} 镜一批）")
        try:
            views = video_runner.submit_jobs(jobs)
        except VideoError as exc:
            for i in chunk:
                shots[i]["status"] = "failed"
                shots[i]["error"] = str(exc)
            save()
            log(f"提交失败：{exc}")
            return False
        active: dict[int, str] = {}
        for i, view in zip(chunk, views):
            jid = view.get("id")
            if not jid:
                shots[i]["status"] = "failed"
                shots[i]["error"] = "未返回任务编号"
                continue
            active[i] = str(jid)
            shots[i]["job_id"] = jid
            shots[i]["status"] = view.get("status") or "waiting"
            shots[i]["error"] = ""
            shots[i]["fraction"] = 0.0
        save()
        last_msg = ""
        while True:
            if _is_cancelled(run_id):
                for jid in active.values():
                    video_runner.cancel_job(jid)
                return False
            changed = False
            for i, jid in list(active.items()):
                s = shots[i]
                if s.get("status") in video_runner.DONE and _shot_done(s):
                    continue
                try:
                    view = video_runner.job_view(jid, 0)
                except VideoError:
                    continue
                info = video_runner.summarize_job(view)
                before = (s.get("status"), s.get("phase"), s.get("error"))
                s["status"] = info.get("status") or s.get("status") or "waiting"
                s["phase"] = info.get("phase")
                s["fraction"] = info.get("fraction")
                s["remaining_seconds"] = info.get("remaining_seconds")
                s["elapsed_seconds"] = info.get("elapsed_seconds")
                s["error"] = info.get("error")
                if s["status"] == "succeeded":
                    lib = video_runner.library_of(view)
                    if lib:
                        s["library_id"] = lib["library_id"]
                        for k in ("seconds", "width", "height", "frames"):
                            if lib.get(k) is not None:
                                s[k] = lib[k]
                    else:
                        s["status"] = "failed"
                        s["error"] = "任务完成但没有返回成片位置"
                if s["status"] in video_runner.DONE:
                    active.pop(i, None)
                if (s.get("status"), s.get("phase"), s.get("error")) != before:
                    changed = True
                    if s.get("status") in ("running", "succeeded", "failed", "cancelled"):
                        if s.get("phase") or s.get("status") != "running":
                            msg = f"第 {chapter} 章 镜{s.get('index')}：{s.get('phase') or s.get('status')}"
                            if s.get("error"):
                                msg += f"（{s['error']}）"
                            log(msg)
            done_n = sum(1 for i in chunk if _shot_done(shots[i]))
            message = f"第 {chapter}/{count} 章镜头生成中（{done_n}/{len(chunk)}）"
            _film_progress(run_id, started_at, shots, "generating", message, list(active.values()))
            if changed or message != last_msg:
                last_msg = message
                save()
            if not active:
                break
            time.sleep(1.5)
        if not all(_shot_done(shots[i]) for i in chunk):
            ok_all = False
            break
    save()
    return ok_all


def _assemble_wait(run_id: str, started_at: str, clips: list[dict], name: str, label: str,
                   log, message_prefix: str) -> dict | None:
    job = {
        "ref": "final", "kind": "assemble", "clips": clips, "transition": "cut",
        "name": name, "label": label[:120],
        "metadata": {"source": "zhujuan-film", "run_id": run_id},
    }
    try:
        view = video_runner.submit_jobs([job])[0]
    except VideoError as exc:
        log(f"{message_prefix}提交失败：{exc}")
        return None
    jid = view.get("id")
    if not jid:
        log(f"{message_prefix}提交失败：未返回任务编号")
        return None
    last = ""
    while True:
        if _is_cancelled(run_id):
            video_runner.cancel_job(str(jid))
            return None
        try:
            cur = video_runner.job_view(str(jid), 5)
        except VideoError:
            time.sleep(2)
            continue
        info = video_runner.summarize_job(cur)
        if info.get("status") in video_runner.DONE:
            break
        msg = f"{message_prefix}：{info.get('phase') or info.get('status') or '进行中'}"
        if msg != last:
            last = msg
            log(msg)
    if info.get("status") != "succeeded":
        log(f"{message_prefix}失败：{info.get('error') or info.get('status')}")
        return None
    lib = video_runner.library_of(cur)
    if not lib:
        log(f"{message_prefix}完成但没有返回成片位置")
    return lib


def _assemble_chapter(run_id: str, started_at: str, title: str, shots: list[dict], idxs: list[int],
                      chapter: int, save, log) -> dict | None:
    libs: list[str] = []
    for i in idxs:
        if not shots[i].get("library_id"):
            log(f"第 {chapter} 章有镜头没有成片，无法合成")
            return None
        libs.append(str(shots[i]["library_id"]))
    label = f"{title[:16]} 第{chapter}章"[:120]
    chunks = _chunk(libs, MAX_SHOTS_PER_BATCH)
    if len(chunks) == 1:
        return _assemble_wait(run_id, started_at, [{"library": x} for x in chunks[0]],
                              f"filmc-{run_id}-{chapter}-{uuid.uuid4().hex[:6]}", label,
                              log, f"第 {chapter} 章合成")
    log(f"第 {chapter} 章 {len(libs)} 个镜头分 {len(chunks)} 段合成")
    parts: list[str] = []
    for gi, group in enumerate(chunks, 1):
        lib = _assemble_wait(run_id, started_at, [{"library": x} for x in group],
                             f"filmc-{run_id}-{chapter}-{gi}-{uuid.uuid4().hex[:6]}",
                             f"{title[:14]} 第{chapter}章-{gi}"[:120], log,
                             f"第 {chapter} 章合成 {gi}/{len(chunks)}")
        if not lib:
            return None
        parts.append(str(lib["library_id"]))
    if len(parts) == 1:
        return _lib_of(parts[0])
    return _assemble_wait(run_id, started_at, [{"library": x} for x in parts],
                          f"filmc-{run_id}-{chapter}-{uuid.uuid4().hex[:6]}", label,
                          log, f"第 {chapter} 章合成")


def _assemble_final(run_id: str, title: str, chapter_libs: list[str], log) -> dict | None:
    remaining = list(chapter_libs)
    round_no = 1
    while len(remaining) > MAX_SHOTS_PER_BATCH:
        chunks = _chunk(remaining, MAX_SHOTS_PER_BATCH)
        log(f"全片分层合成第 {round_no} 轮：{len(remaining)} 段分 {len(chunks)} 组")
        nxt: list[str] = []
        for gi, group in enumerate(chunks, 1):
            lib = _assemble_wait(run_id, "", [{"library": x} for x in group],
                                 f"filmr{round_no}-{gi}-{uuid.uuid4().hex[:6]}",
                                 f"{title[:14]} 第{round_no}轮-{gi}"[:120], log,
                                 f"全片分层合成 {round_no}-{gi}")
            if not lib:
                return None
            nxt.append(str(lib["library_id"]))
        remaining = nxt
        round_no += 1
    return _assemble_wait(run_id, "", [{"library": x} for x in remaining],
                          f"film-{run_id}-{uuid.uuid4().hex[:6]}", title[:120], log, "全片合成")


def _chunk(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]

