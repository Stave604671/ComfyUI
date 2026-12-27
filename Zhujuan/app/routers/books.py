"""小说创作 M1 接口：项目、卷、章、历史版本、大纲、人物/设定卡、关系、事件、搜索。"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from .. import db

router = APIRouter(tags=["novel"])


def _one(conn, sql, args):
    row = conn.execute(sql, args).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return dict(row)


# ---------- projects ----------
@router.get("/projects")
def list_projects():
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute(
            """SELECT p.*,
               (SELECT COUNT(*) FROM chapters c WHERE c.project_id=p.id AND c.deleted_at IS NULL) AS chapter_count,
               (SELECT COALESCE(SUM(LENGTH(c.content)),0) FROM chapters c WHERE c.project_id=p.id AND c.deleted_at IS NULL) AS char_count
               FROM projects p ORDER BY p.updated_at DESC"""
        ))


@router.post("/projects")
def create_project(payload: dict):
    title = (payload.get("title") or "").strip() or "未命名作品"
    t = db.now()
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO projects(title, synopsis, status, created_at, updated_at) VALUES(?,?,?,?,?)",
            (title, payload.get("synopsis", ""), payload.get("status", "draft"), t, t),
        )
        return _one(conn, "SELECT * FROM projects WHERE id=?", (cur.lastrowid,))


@router.get("/projects/{pid}")
def get_project(pid: int):
    with db.connect() as conn:
        return _one(conn, "SELECT * FROM projects WHERE id=?", (pid,))


@router.put("/projects/{pid}")
def update_project(pid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT * FROM projects WHERE id=?", (pid,))
        fields = {k: payload[k] for k in ("title", "synopsis", "status") if k in payload}
        fields["updated_at"] = db.now()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE projects SET {sets} WHERE id=?", (*fields.values(), pid))
        return _one(conn, "SELECT * FROM projects WHERE id=?", (pid,))


@router.delete("/projects/{pid}")
def delete_project(pid: int):
    with db.connect() as conn:
        _one(conn, "SELECT * FROM projects WHERE id=?", (pid,))
        for table in ("relations", "entities", "events", "outline_nodes", "volumes", "chapter_versions", "chapters"):
            if table == "chapter_versions":
                conn.execute("DELETE FROM chapter_versions WHERE chapter_id IN (SELECT id FROM chapters WHERE project_id=?)", (pid,))
            else:
                conn.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
        conn.execute("DELETE FROM projects WHERE id=?", (pid,))
    return {"deleted": pid}


# ---------- volumes ----------
@router.get("/projects/{pid}/volumes")
def list_volumes(pid: int):
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute(
            'SELECT * FROM volumes WHERE project_id=? ORDER BY "order", id', (pid,)))


@router.post("/projects/{pid}/volumes")
def create_volume(pid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT id FROM projects WHERE id=?", (pid,))
        nxt = conn.execute('SELECT COALESCE(MAX("order"),-1)+1 AS n FROM volumes WHERE project_id=?', (pid,)).fetchone()["n"]
        cur = conn.execute(
            'INSERT INTO volumes(project_id, title, "order", created_at) VALUES(?,?,?,?)',
            (pid, payload.get("title") or "新卷", payload.get("order", nxt), db.now()),
        )
        return _one(conn, "SELECT * FROM volumes WHERE id=?", (cur.lastrowid,))


@router.put("/volumes/{vid}")
def update_volume(vid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT * FROM volumes WHERE id=?", (vid,))
        fields = {k: payload[k] for k in ("title", "order") if k in payload}
        if not fields:
            return _one(conn, "SELECT * FROM volumes WHERE id=?", (vid,))
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE volumes SET {sets} WHERE id=?", (*fields.values(), vid))
        return _one(conn, "SELECT * FROM volumes WHERE id=?", (vid,))


@router.delete("/volumes/{vid}")
def delete_volume(vid: int):
    with db.connect() as conn:
        conn.execute("UPDATE chapters SET volume_id=NULL WHERE volume_id=?", (vid,))
        conn.execute("DELETE FROM volumes WHERE id=?", (vid,))
    return {"deleted": vid}


# ---------- chapters ----------
@router.get("/projects/{pid}/chapters")
def list_chapters(pid: int, include_deleted: bool = False):
    sql = 'SELECT * FROM chapters WHERE project_id=?'
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    sql += ' ORDER BY "order", id'
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute(sql, (pid,)))


@router.post("/projects/{pid}/chapters")
def create_chapter(pid: int, payload: dict):
    t = db.now()
    with db.connect() as conn:
        _one(conn, "SELECT id FROM projects WHERE id=?", (pid,))
        nxt = conn.execute('SELECT COALESCE(MAX("order"),-1)+1 AS n FROM chapters WHERE project_id=?', (pid,)).fetchone()["n"]
        cur = conn.execute(
            'INSERT INTO chapters(project_id, volume_id, title, content, "order", summary, status, created_at, updated_at) '
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (pid, payload.get("volume_id"), payload.get("title") or "新章", payload.get("content", ""),
             payload.get("order", nxt), payload.get("summary", ""), payload.get("status", "draft"), t, t),
        )
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (t, pid))
        return _one(conn, "SELECT * FROM chapters WHERE id=?", (cur.lastrowid,))


@router.get("/chapters/{cid}")
def get_chapter(cid: int):
    with db.connect() as conn:
        return _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))


@router.put("/chapters/{cid}")
def update_chapter(cid: int, payload: dict):
    with db.connect() as conn:
        old = _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))
        fields = {k: payload[k] for k in ("title", "content", "volume_id", "order", "summary", "status") if k in payload}
        if not fields:
            return old
        # 内容/标题变化时留历史版本（简单快照）
        if ("content" in fields and fields["content"] != old["content"]) or ("title" in fields and fields["title"] != old["title"]):
            conn.execute(
                "INSERT INTO chapter_versions(chapter_id, title, content, word_count, created_at) VALUES(?,?,?,?,?)",
                (cid, old["title"], old["content"], db.word_count(old["content"]), db.now()),
            )
            # 每章最多保留 50 条快照
            conn.execute(
                "DELETE FROM chapter_versions WHERE chapter_id=? AND id NOT IN "
                "(SELECT id FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC LIMIT 50)",
                (cid, cid),
            )
        fields["updated_at"] = db.now()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE chapters SET {sets} WHERE id=?", (*fields.values(), cid))
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (fields["updated_at"], old["project_id"]))
        return _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))


@router.delete("/chapters/{cid}")
def delete_chapter(cid: int):
    # 软删除，可在回收站恢复
    with db.connect() as conn:
        _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))
        conn.execute("UPDATE chapters SET deleted_at=? WHERE id=?", (db.now(), cid))
    return {"deleted": cid}


@router.post("/chapters/{cid}/restore")
def restore_chapter(cid: int):
    with db.connect() as conn:
        conn.execute("UPDATE chapters SET deleted_at=NULL WHERE id=?", (cid,))
    return {"restored": cid}


@router.get("/chapters/{cid}/versions")
def chapter_versions(cid: int):
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute(
            "SELECT id, chapter_id, title, word_count, created_at FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC", (cid,)))


@router.get("/chapter_versions/{vid}")
def chapter_version_detail(vid: int):
    with db.connect() as conn:
        return _one(conn, "SELECT * FROM chapter_versions WHERE id=?", (vid,))


@router.post("/chapters/{cid}/rollback/{vid}")
def chapter_rollback(cid: int, vid: int):
    with db.connect() as conn:
        cur = _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))
        ver = _one(conn, "SELECT * FROM chapter_versions WHERE id=? AND chapter_id=?", (vid, cid))
        conn.execute(
            "INSERT INTO chapter_versions(chapter_id, title, content, word_count, created_at) VALUES(?,?,?,?,?)",
            (cid, cur["title"], cur["content"], db.word_count(cur["content"]), db.now()),
        )
        conn.execute("UPDATE chapters SET title=?, content=?, updated_at=? WHERE id=?", (ver["title"], ver["content"], db.now(), cid))
        return _one(conn, "SELECT * FROM chapters WHERE id=?", (cid,))


# ---------- search (FTS5) ----------
def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


@router.get("/projects/{pid}/search")
def search(pid: int, q: str = ""):
    q = q.strip()
    if not q:
        return []
    with db.connect() as conn:
        # 中文用 LIKE 子串匹配（FTS5 unicode61 不切分中文词）；纯英文/数字走 FTS5
        if not _has_cjk(q):
            try:
                rows = conn.execute(
                    """SELECT c.id, c.title, snippet(chapters_fts, 1, '', '', '…', 16) AS snippet, bm25(chapters_fts) AS score
                       FROM chapters_fts JOIN chapters c ON c.id=chapters_fts.rowid
                       WHERE chapters_fts MATCH ? AND c.project_id=? AND c.deleted_at IS NULL
                       ORDER BY score LIMIT 30""", (q, pid))
                return db.rows_to_dicts(rows)
            except Exception:
                pass
        like = f"%{q}%"
        rows = conn.execute(
            """SELECT id, title,
                      CASE WHEN instr(content, ?) > 0
                           THEN substr(content, max(instr(content, ?) - 12, 1), 80)
                           ELSE substr(title, 1, 80) END AS snippet
               FROM chapters
               WHERE project_id=? AND deleted_at IS NULL AND (title LIKE ? OR content LIKE ?)
               ORDER BY updated_at DESC LIMIT 30""",
            (q, q, pid, like, like))
        return db.rows_to_dicts(rows)


# ---------- outline ----------
@router.get("/projects/{pid}/outline")
def list_outline(pid: int):
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute(
            'SELECT * FROM outline_nodes WHERE project_id=? ORDER BY "order", id', (pid,)))


@router.post("/projects/{pid}/outline")
def create_outline(pid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT id FROM projects WHERE id=?", (pid,))
        nxt = conn.execute('SELECT COALESCE(MAX("order"),-1)+1 AS n FROM outline_nodes WHERE project_id=?', (pid,)).fetchone()["n"]
        cur = conn.execute(
            'INSERT INTO outline_nodes(project_id, parent_id, kind, title, content, "order", chapter_id, created_at) VALUES(?,?,?,?,?,?,?,?)',
            (pid, payload.get("parent_id"), payload.get("kind", "node"), payload.get("title") or "新节点",
             payload.get("content", ""), payload.get("order", nxt), payload.get("chapter_id"), db.now()),
        )
        return _one(conn, "SELECT * FROM outline_nodes WHERE id=?", (cur.lastrowid,))


@router.put("/outline/{oid}")
def update_outline(oid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT * FROM outline_nodes WHERE id=?", (oid,))
        fields = {k: payload[k] for k in ("parent_id", "kind", "title", "content", "order", "chapter_id") if k in payload}
        if fields:
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE outline_nodes SET {sets} WHERE id=?", (*fields.values(), oid))
        return _one(conn, "SELECT * FROM outline_nodes WHERE id=?", (oid,))


@router.delete("/outline/{oid}")
def delete_outline(oid: int):
    with db.connect() as conn:
        conn.execute("UPDATE outline_nodes SET parent_id=NULL WHERE parent_id=?", (oid,))
        conn.execute("DELETE FROM outline_nodes WHERE id=?", (oid,))
    return {"deleted": oid}


# ---------- entities (人物/地点/道具/势力) ----------
@router.get("/projects/{pid}/entities")
def list_entities(pid: int, kind: str | None = None):
    sql = "SELECT * FROM entities WHERE project_id=?"
    args: list = [pid]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    with db.connect() as conn:
        items = db.rows_to_dicts(conn.execute(sql + " ORDER BY kind, id", args))
    for it in items:
        try:
            it["card"] = json.loads(it.pop("card_json") or "{}")
        except ValueError:
            it["card"] = {}
    return items


@router.post("/projects/{pid}/entities")
def create_entity(pid: int, payload: dict):
    t = db.now()
    card = payload.get("card") or {}
    with db.connect() as conn:
        _one(conn, "SELECT id FROM projects WHERE id=?", (pid,))
        cur = conn.execute(
            "INSERT INTO entities(project_id, kind, name, card_json, created_at, updated_at) VALUES(?,?,?,?,?,?)",
            (pid, payload.get("kind", "character"), payload.get("name") or "未命名角色",
             json.dumps(card, ensure_ascii=False), t, t),
        )
        return _entity(conn, cur.lastrowid)


def _entity(conn, eid):
    row = _one(conn, "SELECT * FROM entities WHERE id=?", (eid,))
    row["card"] = json.loads(row.pop("card_json") or "{}")
    return row


@router.put("/entities/{eid}")
def update_entity(eid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT * FROM entities WHERE id=?", (eid,))
        fields = {}
        for k in ("kind", "name"):
            if k in payload:
                fields[k] = payload[k]
        if "card" in payload:
            fields["card_json"] = json.dumps(payload["card"] or {}, ensure_ascii=False)
        if fields:
            fields["updated_at"] = db.now()
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE entities SET {sets} WHERE id=?", (*fields.values(), eid))
        return _entity(conn, eid)


@router.delete("/entities/{eid}")
def delete_entity(eid: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM relations WHERE from_id=? OR to_id=?", (eid, eid))
        conn.execute("DELETE FROM entities WHERE id=?", (eid,))
    return {"deleted": eid}


# ---------- relations ----------
@router.get("/projects/{pid}/relations")
def list_relations(pid: int):
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute("SELECT * FROM relations WHERE project_id=? ORDER BY id", (pid,)))


@router.post("/projects/{pid}/relations")
def create_relation(pid: int, payload: dict):
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO relations(project_id, from_id, to_id, kind, strength, note) VALUES(?,?,?,?,?,?)",
            (pid, payload["from_id"], payload["to_id"], payload.get("kind", "关系"),
             int(payload.get("strength", 0)), payload.get("note", "")),
        )
        return _one(conn, "SELECT * FROM relations WHERE id=?", (cur.lastrowid,))


@router.delete("/relations/{rid}")
def delete_relation(rid: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM relations WHERE id=?", (rid,))
    return {"deleted": rid}


# ---------- events（时间线） ----------
@router.get("/projects/{pid}/events")
def list_events(pid: int):
    with db.connect() as conn:
        return db.rows_to_dicts(conn.execute("SELECT * FROM events WHERE project_id=? ORDER BY COALESCE(day, 999999), id", (pid,)))


@router.post("/projects/{pid}/events")
def create_event(pid: int, payload: dict):
    with db.connect() as conn:
        _one(conn, "SELECT id FROM projects WHERE id=?", (pid,))
        cur = conn.execute(
            "INSERT INTO events(project_id, day, title, content, participants, chapter_id, created_at) VALUES(?,?,?,?,?,?,?)",
            (pid, payload.get("day"), payload.get("title") or "事件", payload.get("content", ""),
             payload.get("participants", ""), payload.get("chapter_id"), db.now()),
        )
        return _one(conn, "SELECT * FROM events WHERE id=?", (cur.lastrowid,))


@router.delete("/events/{eid}")
def delete_event(eid: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM events WHERE id=?", (eid,))
    return {"deleted": eid}
