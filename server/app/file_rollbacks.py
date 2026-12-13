"""Prepare and audit operator-triggered restores on the originating host."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .models import AgentSource, Event, EventType
from .operations import operation_identity
from .pathutil import PathContext, canonicalize, is_within
from .permission_reviews import one, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_snapshots (
    event_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    connection_id TEXT,
    agent TEXT NOT NULL,
    path TEXT NOT NULL,
    identity TEXT NOT NULL,
    content TEXT,
    digest TEXT,
    before_state TEXT NOT NULL DEFAULT 'unavailable'
);
CREATE INDEX IF NOT EXISTS file_snapshots_session ON file_snapshots(session_id,event_id);
CREATE INDEX IF NOT EXISTS file_snapshots_operation
    ON file_snapshots(session_id,operation_id,connection_id,agent);
CREATE TABLE IF NOT EXISTS file_write_digests (
    event_id INTEGER PRIMARY KEY,
    connection_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    target TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_rollback_requests (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    triggered_by TEXT NOT NULL,
    request_key TEXT NOT NULL,
    mode TEXT NOT NULL,
    at REAL NOT NULL,
    double_confirmed INTEGER NOT NULL,
    plan TEXT NOT NULL,
    response TEXT,
    UNIQUE(session_id,triggered_by,request_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS file_rollback_active
    ON file_rollback_requests(session_id) WHERE response IS NULL;
CREATE TABLE IF NOT EXISTS file_rollback_confirmations (
    token_hash TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    plan TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS file_rollbacks_completed (
    event_id INTEGER PRIMARY KEY,
    rollback_id INTEGER NOT NULL
);
"""


def content_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def normalize_digest(value):
    if isinstance(value, str) and re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", value):
        return "sha256:" + value.removeprefix("sha256:").lower()
    return None


def without_snapshot_content(ev, payload=None):
    payload = ev.payload if payload is None else payload
    if ev.type.value in ("fs_write_intent", "tool_pre_execute") and ev.payload.get("write_intent") is True:
        return {key: value for key, value in payload.items() if key != "content"}
    return payload


async def record_evidence(db, ev, event_id):
    connection_id = ev._connection_id
    payload = ev.payload
    operation_id = operation_identity(payload)
    if operation_id is None:
        return
    digest = normalize_digest(payload.get("content_digest"))
    kind = ev.type.value
    is_result = kind == "tool_result" and payload.get("state") == "success" and connection_id and digest
    is_snapshot = kind in ("fs_write_intent", "tool_pre_execute") and payload.get("write_intent") is True
    if not is_result and not is_snapshot:
        return
    async with db.execute(
        "SELECT COALESCE(t.client_os,b.client_os),COALESCE(t.workspace_root,t.work_dir,b.workspace_root) "
        "FROM session_bindings b JOIN tasks t ON t.task_id=b.task_id WHERE b.session_id=?",
        (ev.session_id,),
    ) as cursor:
        binding = await cursor.fetchone()
    os_family, root_path = binding if binding else (None, None)
    context = PathContext(os_family=os_family, workspace_root=root_path)
    if is_result:
        target = payload.get("target") or payload.get("path")
        identity = None
        if isinstance(target, str) and target:
            resolved = canonicalize(target, context)
            if not resolved.error_code and not resolved.unresolved:
                identity = resolved.identity
        elif "target" not in payload and "path" not in payload:
            # CodeArts can send a write digest without repeating the target.
            # Recover it only from unambiguous evidence on the same connection.
            async with db.execute(
                "SELECT DISTINCT identity FROM file_snapshots "
                "WHERE session_id=? AND operation_id=? AND connection_id=? AND agent=? LIMIT 2",
                (ev.session_id, operation_id, connection_id, ev.agent.value),
            ) as cursor:
                candidates = await cursor.fetchall()
            if len(candidates) == 1:
                identity = candidates[0][0]
        if identity:
            await db.execute("INSERT INTO file_write_digests VALUES(?,?,?,?)",
                             (event_id, connection_id, digest, identity))
        return
    path = payload.get("path")
    if not isinstance(path, str) or not path or len(path) > 2048:
        return
    target = canonicalize(path, context)
    root = canonicalize(root_path, context) if root_path else None
    inside = (root and not root.error_code and not root.unresolved and not target.error_code
              and not target.unresolved and target.identity != root.identity
              and is_within(target.identity, root.identity))
    content = payload.get("content")
    if (inside and payload.get("existed") is not False and payload.get("file_existed") is not False
            and isinstance(content, str) and len(content) <= 1024 * 1024):
        encoded = content.encode("utf-8", errors="surrogatepass")
        valid = (len(encoded) <= 1024 * 1024 and content_hash(encoded) == digest
                 and not re.search(r"[\ud800-\udfff]", content))
    else:
        valid = False
    existence = [payload.get('existed'), payload.get('file_existed')]
    missing_valid = (inside and any(value is False for value in existence)
                     and not any(value is True for value in existence)
                     and payload.get('snapshot_state') in (None, 'missing')
                     and content in (None, '')
                     and (payload.get('content_digest') is None or digest == content_hash(b'')))
    before_state = 'missing' if missing_valid else 'present' if valid else 'unavailable'
    # An observation without a snapshot still appears with an explicit reason.
    await db.execute("INSERT INTO file_snapshots "
                     "(event_id,session_id,operation_id,connection_id,agent,path,identity,content,digest,before_state) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (event_id, ev.session_id, operation_id, connection_id, ev.agent.value,
                      target.path if inside else path, target.identity if inside else path,
                      content if valid else None, digest if valid else None, before_state))


class RollbackBody(BaseModel):
    mode: Literal["file_chain", "selected", "session_all"] = "file_chain"
    operation_id: str | None = Field(None, max_length=256)
    operation_ids: list[str] = Field(default_factory=list, max_length=100)
    file_path: str | None = Field(None, max_length=2048)
    confirm_token: str | None = Field(None, max_length=256)
    triggered_by: str = Field("", max_length=128)


class SnapshotBody(BaseModel):
    operation_id: str = Field(min_length=1, max_length=256)
    path: str = Field(min_length=1, max_length=2048)
    content: str = Field(max_length=1024 * 1024)
    content_digest: str = Field(max_length=80)
    existed: bool = True
    write_intent: Literal[True] = True


def mask_file(path):
    return "…/" + path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


async def snapshot_rows(db, sid):
    async with db.execute(
        """SELECT s.event_id,s.session_id,s.operation_id,s.connection_id,s.agent,s.path,
                  s.identity,s.digest,s.before_state,o.at,
                  d.digest AS after_digest,
                  x.state AS execution_state, a.verdict,c.rollback_id AS restored_by
           FROM file_snapshots s
           JOIN operation_evidence o ON o.event_id=s.event_id
           JOIN audit_log a ON a.id=o.audit_id
           LEFT JOIN file_rollbacks_completed c ON c.event_id=s.event_id
           LEFT JOIN operation_evidence x ON x.event_id=(
             SELECT e.event_id FROM operation_evidence e
             WHERE e.operation_id=s.operation_id AND e.session_id=s.session_id
             AND e.segment='execution' AND e.event_id>s.event_id ORDER BY e.event_id DESC LIMIT 1
           )
           LEFT JOIN file_write_digests d ON d.event_id=x.event_id
                AND d.connection_id=s.connection_id AND d.target=s.identity
           WHERE s.session_id=? ORDER BY s.event_id""", (sid,),
    ) as cursor:
        rows = [dict(row) async for row in cursor]
    # The dedicated write-intent frame supersedes the metadata-only pre-execute frame.
    by_operation_file = {}
    for row in rows:
        key = (row["operation_id"], row["identity"])
        old = by_operation_file.get(key)
        if old and old.get('_snapshot_conflict'):
            continue
        if (old and old['before_state'] != 'unavailable' and row['before_state'] != 'unavailable'
                and (old['before_state'], old['digest'], old['connection_id'])
                != (row['before_state'], row['digest'], row['connection_id'])):
            by_operation_file[key] = dict(row, before_state='unavailable', digest=None, _snapshot_conflict=True)
        elif old is None or row['before_state'] != 'unavailable':
            by_operation_file[key] = row
    return sorted(by_operation_file.values(), key=lambda row: row["event_id"])


def unavailable(row):
    if row["restored_by"]:
        return "该版本已回滚，无需再次写回。"
    if row['before_state'] == 'unavailable' or (row['before_state'] == 'present' and not row['digest']):
        return "没有通过校验的操作前文件快照。"
    if row["execution_state"] != "success" or not row["after_digest"]:
        return "缺少同一宿主报告的写入成功结果或写后文件摘要。"
    return None


def pending_by_file(rows):
    by_file = defaultdict(list)
    for row in rows:
        if not row["restored_by"] and row["execution_state"] not in ("fail", "not_executed"):
            by_file[row["identity"]].append(row)
    return by_file


def group_problem(group, file_history):
    for row in group:
        if reason := unavailable(row):
            return "E_NOT_ROLLBACKABLE", reason, row
    if file_history[-len(group):] != group:
        return "E_ROLLBACK_CONFLICT", "所选版本之后有其他写入，请先回滚后续版本。", file_history[-1]
    for older, newer in zip(group, group[1:]):
        if older["after_digest"] != newer["digest"] or older["connection_id"] != newer["connection_id"]:
            return "E_ROLLBACK_CONFLICT", "相邻版本的文件摘要或宿主连接不连续。", newer
    return None


def plan_groups(rows, by_file, body):
    if body.mode == "session_all":
        return list(by_file.values())
    if body.mode == "file_chain":
        if not (body.operation_id or body.file_path):
            raise HTTPException(409, "E_NOT_ROLLBACKABLE")
        matching = [row for row in rows
                    if (not body.operation_id or row["operation_id"] == body.operation_id)
                    and (not body.file_path or row["path"] == body.file_path)]
        identities = {row["identity"] for row in matching}
        if len(identities) > 1:
            raise HTTPException(409, "E_ROLLBACK_CONFLICT")
        if not identities:
            return []
        group = by_file.get(matching[0]["identity"], [])
        if body.operation_id:
            anchor = matching[0]
            group = group[group.index(anchor):] if anchor in group else []
        return [group] if group else []
    choices = set(body.operation_ids)
    groups = [[row for row in group if row["operation_id"] in choices] for group in by_file.values()]
    groups = [group for group in groups if group]
    known = {row["operation_id"] for group in groups for row in group}
    known.update(row["operation_id"] for row in rows if row["restored_by"])
    if not choices or not choices <= known:
        raise HTTPException(409, "E_NOT_ROLLBACKABLE")
    return groups


def summarize(results):
    return {state: sum(row["result"] == state for row in results)
            for state in ("success", "failed", "conflict", "unconfirmed")}


def execution_response(response):
    results = response["results"]
    for code in ("E_ROLLBACK_CONFLICT", "E_NOT_ROLLBACKABLE", "E_LEASE_CONFLICT"):
        if results and all(row.get("error_code") == code for row in results):
            return JSONResponse({"code": code, **response}, status_code=409)
    return response


async def recover_interrupted(store):
    async with transaction(store, write=True) as db:
        async with db.execute("SELECT id,plan FROM file_rollback_requests WHERE response IS NULL") as cursor:
            interrupted = [dict(row) async for row in cursor]
        for row in interrupted:
            results = [{"operation_id": operation_id, "result": "unconfirmed",
                        "reason": "Hub 在确认写回前重启，请核对宿主文件。"}
                       for group in json.loads(row["plan"]) for operation_id in group]
            response = {"accepted": True, "rollback_id": row["id"], "results": results,
                        "summary": summarize(results)}
            await db.execute("UPDATE file_rollback_requests SET response=? WHERE id=?",
                             (json.dumps(response, ensure_ascii=False), row["id"]))


def build_router(get_store, authenticate, check_scope, get_hub, process_event):
    router = APIRouter()

    async def authorize(token, sid, *, mutate=False):
        principal = authenticate(token, roles=("admin", "exec") if mutate else ("admin", "exec", "reader"))
        await check_scope(principal, sid, allow_legacy_binding=False)
        return principal

    @router.post("/sessions/{sid}/write-snapshot")
    async def upload_snapshot(sid: str, body: SnapshotBody, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(x_agentguard_token, sid, mutate=True)
        normalized = normalize_digest(body.content_digest)
        try:
            encoded = body.content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise HTTPException(422, "E_SNAPSHOT_DIGEST") from exc
        if (not body.operation_id.strip() or len(encoded) > 1024 * 1024
                or normalized != content_hash(encoded)):
            raise HTTPException(422, "E_SNAPSHOT_DIGEST")
        event = Event(session_id=sid, agent=AgentSource.CODEARTS, type=EventType.FS_WRITE_INTENT,
                      timestamp=time.time(),
                      payload={**body.model_dump(), "call_id": f"snapshot:{body.operation_id}"})
        event._principal = principal
        result = await process_event(event)
        if result["verdict"] == "block":
            raise HTTPException(409, result.get("error_code", "E_NOT_ROLLBACKABLE"))
        async with transaction(get_store()) as db:
            stored = await one(db, "SELECT event_id,digest,before_state FROM file_snapshots WHERE session_id=? "
                               "AND operation_id=? ORDER BY event_id DESC LIMIT 1",
                               (sid, body.operation_id))
        if (stored is None or stored['before_state'] != ('present' if body.existed else 'missing')
                or body.existed and stored["digest"] != normalized):
            raise HTTPException(409, "E_NOT_ROLLBACKABLE")
        return {"accepted": True, "snapshot_ref": stored["event_id"], 'before_state': stored['before_state']}

    @router.get("/sessions/{sid}/rollback-candidates")
    async def candidates(sid: str, x_agentguard_token: str | None = Header(None)):
        await authorize(x_agentguard_token, sid)
        async with transaction(get_store()) as db:
            rows = await snapshot_rows(db, sid)
        by_file = pending_by_file(rows)
        items = []
        for row in rows:
            history = by_file.get(row["identity"], [])
            group = history[history.index(row):] if row in history else []
            problem = group_problem(group, history) if group else None
            reason = unavailable(row) or (problem[1] if problem else None)
            items.append({
                "operation_id": row["operation_id"], "affected_file": mask_file(row["path"]),
                "at": row["at"], "rollbackable": bool(group) and reason is None,
                "snapshot_ref": row["event_id"] if row['before_state'] != 'unavailable' else None,
                "restore_state": row['before_state'],
                "restore_action": 'remove' if row['before_state'] == 'missing' else 'write',
                "suggested_scope": "file_chain", "operation_count": len(group),
                "suspect_reason": ("写入观测触发规则提示。" if row["verdict"] == "suspicious"
                                   else "已观测到文件写入，可人工核对。"),
                "not_rollbackable_reason": reason,
                "blocking_operation_id": problem[2]["operation_id"] if problem else None,
            })
        return {"items": items}

    @router.post("/sessions/{sid}/rollback-confirmation")
    async def confirmation(sid: str, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, roles=("admin",))
        token = secrets.token_urlsafe(32)
        now = time.time()
        async with transaction(get_store(), write=True) as db:
            rows = [row for row in await snapshot_rows(db, sid) if not row["restored_by"]]
            await db.execute("DELETE FROM file_rollback_confirmations WHERE expires_at<=?", (now,))
            await db.execute("INSERT INTO file_rollback_confirmations VALUES(?,?,?,?,?)",
                             (content_hash(token.encode()), sid, principal.subject,
                              json.dumps([row["event_id"] for row in rows]), now + 120))
        return {"confirm_token": token, "expires_at": now + 120, "operation_count": len(rows),
                "remove_file_count": sum(group[0]['before_state'] == 'missing'
                                         for group in pending_by_file(rows).values())}

    @router.post("/sessions/{sid}/rollback")
    async def rollback(sid: str, body: RollbackBody, x_agentguard_token: str | None = Header(None),
                       idempotency_key: str | None = Header(None, max_length=128)):
        principal = authenticate(x_agentguard_token, roles=('admin',))
        await check_scope(principal, sid, allow_legacy_binding=False)
        if body.triggered_by != principal.subject:
            raise HTTPException(400, "E_ROLLBACK_NO_TRIGGER")
        dangerous = body.mode == "session_all"
        if dangerous and "admin" not in principal.roles:
            raise HTTPException(403, "E_AUTH_FORBIDDEN")
        if dangerous and not body.confirm_token:
            raise HTTPException(409, "E_ROLLBACK_NEED_CONFIRM")
        store = get_store()
        request_data = body.model_dump(exclude=set() if dangerous else {"confirm_token"})
        request_key = idempotency_key or content_hash(json.dumps(request_data, sort_keys=True).encode())
        async with transaction(store, write=True) as db:
            existing = await one(db, "SELECT id,response FROM file_rollback_requests "
                                 "WHERE session_id=? AND triggered_by=? AND request_key=?",
                                 (sid, principal.subject, request_key))
            if existing:
                if existing["response"] is None:
                    return {"accepted": True, "rollback_id": existing["id"], "pending": True}
                return execution_response({**json.loads(existing["response"]), "replayed": True})
            rows = await snapshot_rows(db, sid)
            if dangerous:
                digest = content_hash((body.confirm_token or "").encode())
                token = await db.execute(
                    "DELETE FROM file_rollback_confirmations WHERE token_hash=? AND session_id=? "
                    "AND actor=? AND plan=? AND expires_at>?",
                    (digest, sid, principal.subject,
                     json.dumps([row["event_id"] for row in rows if not row["restored_by"]]), time.time()),
                )
                if token.rowcount != 1:
                    raise HTTPException(409, "E_ROLLBACK_NEED_CONFIRM")
            by_file = pending_by_file(rows)
            groups = plan_groups(rows, by_file, body)
            if not groups:
                completed = [
                    row for row in rows if row["restored_by"] and (
                        dangerous or row["operation_id"] == body.operation_id
                        or row["operation_id"] in body.operation_ids
                        or (body.file_path and row["path"] == body.file_path)
                    )
                ]
                if completed:
                    results = [{"operation_id": row["operation_id"], "file": mask_file(row["path"]),
                                "result": "success", "noop": True, "reason": "已回滚，无变化。"}
                               for row in completed]
                    return {"accepted": True, "replayed": True, "results": results, "summary": summarize(results)}
                raise HTTPException(409, "E_NOT_ROLLBACKABLE")
            if await one(db, "SELECT 1 FROM file_rollback_requests WHERE session_id=? AND response IS NULL", (sid,)):
                raise HTTPException(409, "E_ROLLBACK_CONFLICT")
            plan = [[row["operation_id"] for row in group] for group in groups]
            cur = await db.execute(
                "INSERT INTO file_rollback_requests(session_id,triggered_by,request_key,mode,at,double_confirmed,"
                "plan) VALUES(?,?,?,?,?,?,?)", (sid, principal.subject, request_key, body.mode, time.time(),
                                               int(dangerous), json.dumps(plan)),
            )
            rollback_id = cur.lastrowid
        results = []
        try:
            for group in groups:
                first, last = group[0], group[-1]
                problem = group_problem(group, by_file[first["identity"]])
                if problem:
                    code, reason, blocker = problem
                    outcome = {"result": "conflict" if code == "E_ROLLBACK_CONFLICT" else "failed",
                               "reason": reason, "error_code": code,
                               "blocking_operation_id": blocker["operation_id"]}
                else:
                    async with transaction(store) as db:
                        snapshot = await one(db, "SELECT content FROM file_snapshots WHERE event_id=?",
                                             (first["event_id"],))
                    restore_args = {
                        "operation_id": first["operation_id"], "session_id": sid, "mode": body.mode,
                        "path": first["path"],
                        "expect_current_digest": last["after_digest"], "triggered_by": principal.subject,
                    }
                    if first['before_state'] == 'missing':
                        restore_args['remove'] = True
                    else:
                        restore_args.update(content=snapshot['content'], content_digest=first['digest'])
                    outcome = await get_hub().restore_snapshot(first["agent"], first["connection_id"], restore_args)
                results.extend({"operation_id": row["operation_id"], "file": mask_file(row["path"]),
                                "snapshot_ref": row["event_id"], "restore_digest": first["digest"],
                                "restore_state": first['before_state'],
                                **outcome} for row in group)
        finally:
            response = {"accepted": True, "rollback_id": rollback_id,
                        "results": results, "summary": summarize(results),
                        "pending": len(results) < sum(map(len, groups))}
            async with transaction(store, write=True) as db:
                await db.executemany("INSERT OR IGNORE INTO file_rollbacks_completed VALUES(?,?)",
                                     [(item["snapshot_ref"], rollback_id) for item in results
                                      if item["result"] == "success"])
                await db.execute("UPDATE file_rollback_requests SET response=? WHERE id=?",
                                 (json.dumps(response, ensure_ascii=False), rollback_id))
        return execution_response(response)

    @router.get("/sessions/{sid}/rollbacks")
    async def rollbacks(sid: str, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(x_agentguard_token, sid)
        async with transaction(get_store()) as db:
            async with db.execute(
                "SELECT id,triggered_by,mode,at,double_confirmed,plan,response FROM file_rollback_requests "
                "WHERE session_id=? AND (? OR mode<>'session_all') ORDER BY id DESC LIMIT 100",
                (sid, "admin" in principal.roles),
            ) as cursor:
                rows = [dict(row) async for row in cursor]
        return {"items": [{**row, "double_confirmed": bool(row["double_confirmed"]),
                           "plan": json.loads(row["plan"]),
                           "response": json.loads(row["response"]) if row["response"] else None}
                          for row in rows]}

    return router
