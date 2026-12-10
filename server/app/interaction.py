"""Authenticated user workflows; execution credentials never approve requests."""
import hashlib
import json
import time
from pathlib import Path
from typing import Literal

import aiosqlite
from fastapi import APIRouter, Header, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .audit import redact_payload
from .pathutil import PathContext, canonicalize, is_within, normalize_os_family


SCHEMA = """
CREATE TABLE IF NOT EXISTS denied_resolutions (
 audit_id INTEGER PRIMARY KEY, action TEXT NOT NULL, scope TEXT,
 auth_id INTEGER, principal TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS automatic_boundaries (
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, path TEXT NOT NULL,
 operation TEXT NOT NULL, max_uses INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0,
 expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, principal TEXT NOT NULL);
"""


async def try_automatic_boundary(store, auth_id: int, principal) -> bool:
    """Consume only an explicit, bounded user delegation, in one transaction."""
    async with aiosqlite.connect(store.db_path) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        auth = await (await db.execute("SELECT * FROM task_authorizations WHERE id=? AND decision='pending'", (auth_id,))).fetchone()
        if not auth or not auth["path_canonical"] or not auth["session_id"]:
            return False
        binding = await (await db.execute("SELECT * FROM session_bindings WHERE session_id=?", (auth["session_id"],))).fetchone()
        if not binding or binding["task_id"] != auth["task_id"]:
            return False
        if "admin" not in principal.roles and binding["principal"] != principal.subject:
            return False
        boundaries = await (await db.execute(
            "SELECT * FROM automatic_boundaries WHERE task_id=? AND operation=? "
            "AND revoked=0 AND uses<max_uses AND expires_at>? ORDER BY id",
            (auth["task_id"], auth["operation"], time.time()))).fetchall()
        for boundary in boundaries:
            if not is_within(auth["path_canonical"], boundary["path"]):
                continue
            now = time.time()
            if auth["expires_at"] is not None and auth["expires_at"] <= now:
                return False
            await db.execute("UPDATE automatic_boundaries SET uses=uses+1 WHERE id=?", (boundary["id"],))
            await db.execute(
                "UPDATE task_authorizations SET confirmed=1,decision='confirmed',confirmed_by=?,"
                "confirmed_by_principal=?,confirmation_provenance=?,confirmed_at=?,one_time=1 WHERE id=?",
                (boundary["principal"], boundary["principal"], f"boundary:{boundary['id']}", now, auth_id))
            await db.execute("INSERT INTO admin_audit(principal,action,target,result,at) VALUES(?,?,?,?,?)",
                (boundary["principal"], "boundary_grant", str(auth_id), "ok", now))
            await db.commit()
            return True
        return False


class ResolveDenied(BaseModel):
    action: Literal["allow", "ignore"]
    scope: Literal["once", "session", "task", "long_term"] = "once"


class BoundaryBody(BaseModel):
    task_id: str
    path: str
    operation: Literal["read", "write"]
    max_uses: int = Field(default=5, ge=1, le=100)
    ttl_seconds: int = Field(default=3600, ge=1, le=86400)


def build_router(api, *, include_suggestions: bool = False) -> APIRouter:
    router = APIRouter()

    async def rows(sql, params=()):
        async with aiosqlite.connect(api.store.db_path) as db:
            db.row_factory = aiosqlite.Row
            return [dict(r) for r in await (await db.execute(sql, params)).fetchall()]

    def reader(token):
        return api._check_auth(token, roles=("admin", "exec", "reader"))

    def visible(principal):
        if "admin" in principal.roles:
            return "1=1", []
        if principal.allowed_sessions:
            marks = ",".join("?" for _ in principal.allowed_sessions)
            return f"b.principal=? AND b.session_id IN ({marks})", [principal.subject, *sorted(principal.allowed_sessions)]
        return "b.principal=?", [principal.subject]

    async def canonical_target(task_id, raw):
        task = await api.store.get_task(task_id)
        if not task:
            raise HTTPException(404, "task not found")
        ctx = PathContext(normalize_os_family(task.get("client_os")) or "", task.get("workspace_root") or task["work_dir"])
        if ctx.os_family not in ("windows", "posix"):
            raise HTTPException(422, "E_PATH_CONTEXT_REQUIRED")
        target = canonicalize(raw, ctx)
        root = canonicalize(task["work_dir"], ctx)
        if (target.error_code or target.unresolved or root.error_code
                or not is_within(target.identity, root.identity)):
            raise HTTPException(422, "E_SUGGESTION_OUT_OF_SCOPE")
        return task, ctx, target

    @router.get("/console", include_in_schema=False)
    async def console():
        return FileResponse(Path(__file__).parent / "static" / "console.html",
                            headers={"Cache-Control": "no-store",
                                     "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'"})

    @router.get("/console/{asset}", include_in_schema=False)
    async def console_asset(asset: Literal["console.js", "console.css"]):
        return FileResponse(Path(__file__).parent / "static" / asset,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @router.get("/approvals")
    async def approvals(limit: int = Query(100, ge=1, le=500),
                        include_targets: bool = False,
                        status: str | None = Query(
                            None, pattern="^(pending|confirmed|cancelled|expired|consumed)$"),
                        x_agentguard_token: str | None = Header(None),
                        x_agentguard_approval: str | None = Header(None)):
        principal = (api._check_approval(x_agentguard_approval)
                     if isinstance(x_agentguard_approval, str) else reader(x_agentguard_token))
        clause, params = visible(principal)
        now = time.time()
        extra: list[str] = []
        extra_params: list = []
        if status == "pending":
            extra.append("a.confirmed=0 AND a.consumed_at IS NULL "
                         "AND (a.decision IS NULL OR a.decision='pending') "
                         "AND (a.expires_at IS NULL OR a.expires_at > ?)")
            extra_params.append(now)
        elif status == "confirmed":
            extra.append("a.consumed_at IS NULL AND "
                         "(a.decision='confirmed' OR (a.decision IS NULL AND a.confirmed=1))")
        elif status == "cancelled":
            extra.append("a.decision='cancelled'")
        elif status == "expired":
            extra.append("a.consumed_at IS NULL AND a.expires_at IS NOT NULL "
                         "AND a.expires_at <= ?")
            extra_params.append(now)
        elif status == "consumed":
            extra.append("a.consumed_at IS NOT NULL")
        where = clause + (" AND " + " AND ".join(extra) if extra else "")
        # 有效待审批优先排序（排除已过期 pending），避免历史/过期把有效 pending 挤出（P2）。
        result = await rows(
            "SELECT a.*,b.principal AS owner FROM task_authorizations a "
            "LEFT JOIN session_bindings b ON b.session_id=a.session_id "
            f"WHERE {where} "
            "ORDER BY (CASE WHEN a.confirmed=0 AND a.consumed_at IS NULL "
            "AND (a.decision IS NULL OR a.decision='pending') "
            "AND (a.expires_at IS NULL OR a.expires_at > ?) THEN 0 ELSE 1 END), "
            "a.id DESC LIMIT ?", (*params, *extra_params, now, limit))
        if include_targets and "admin" not in principal.roles:
            raise HTTPException(403, "E_PAYLOAD_FORBIDDEN")
        for item in result:
            item["status"] = await api.store.authorization_status(item["id"])
            item["target_hint"] = hashlib.sha256(item["path"].encode()).hexdigest()[:10]
            if not include_targets:
                item["path"] = "<目标已脱敏>"
                item.pop("path_canonical", None)
                item.pop("workspace_root", None)
                item["reason"] = "权限变更申请，请核对操作与目标后决定"
        await api.store.insert_admin_audit(principal.subject, "approvals_view", "approvals",
                                         result="targets" if include_targets else "redacted")
        return result

    @router.get("/denied")
    async def denied(response: Response,
                     limit: int = Query(100, ge=1, le=500),
                     offset: int = Query(0, ge=0), include_targets: bool = False,
                     state: str | None = Query(None, pattern="^(pending|resolved)$"),
                     audit_id: int | None = Query(None, alias="id", ge=1),
                     x_agentguard_token: str | None = Header(None)):
        principal = reader(x_agentguard_token)
        if include_targets and "admin" not in principal.roles:
            raise HTTPException(403, "E_PAYLOAD_FORBIDDEN")
        clause, params = visible(principal)
        filter_clause, filter_params = "", []
        if state == "pending":
            filter_clause = " AND r.audit_id IS NULL"
        elif state == "resolved":
            filter_clause = " AND r.audit_id IS NOT NULL"
        if audit_id is not None:
            # 按 id 精确取单条，供放行前展示真实目标；不受分页/状态窗口限制（P2）。
            filter_clause += " AND a.id=?"
            filter_params.append(audit_id)
        total_rows = await rows(
            "SELECT COUNT(*) AS n FROM audit_log a "
            "LEFT JOIN session_bindings b ON b.session_id=a.session_id "
            "LEFT JOIN denied_resolutions r ON r.audit_id=a.id "
            f"WHERE a.verdict='block' AND {clause}{filter_clause}",
            (*params, *filter_params))
        response.headers["X-Total-Count"] = str(total_rows[0]["n"] if total_rows else 0)
        result = await rows(
            "SELECT a.*,r.action AS resolution,r.scope AS grant_scope,r.auth_id "
            "FROM audit_log a LEFT JOIN session_bindings b ON b.session_id=a.session_id "
            "LEFT JOIN denied_resolutions r ON r.audit_id=a.id "
            f"WHERE a.verdict='block' AND {clause}{filter_clause} "
            "ORDER BY (CASE WHEN r.audit_id IS NULL THEN 0 ELSE 1 END), a.id DESC "
            "LIMIT ? OFFSET ?",
            (*params, *filter_params, limit, offset))
        for item in result:
            payload = json.loads(item.get("payload") or "{}")
            item["target"] = payload.get("path", "") if include_targets else "<目标已脱敏>"
            item["operation"] = payload.get("operation")
            item["tool"] = payload.get("tool", item["type"])
            item["state"] = item["resolution"] or "pending"
            item["payload"] = redact_payload(item.get("payload") or "{}")
            if not include_targets:
                reason = item["reason"] or ""
                item["reason"] = ("目标超出任务工作目录" if "越界" in reason else
                                  "当前路径规则禁止此操作" if "禁止" in reason else
                                  "会话尚未绑定任务，请先完成绑定" if "未绑定" in reason else
                                  "路径或操作参数不足，无法安全执行" if "路径" in reason or "operation" in reason else
                                  "完整性核对未通过，需管理员复核" if "完整性" in reason else
                                  "命中安全限制，请管理员查看具体依据")
                if item.get("permission_basis"):
                    item["permission_basis"] = "任务路径规则（目标已脱敏）"
            if not item.get("permission_basis"):
                item["permission_basis"] = "依据缺失，需复核"
            item["rule_ref"] = None
            if item.get("task_id"):
                original_basis = item.get("permission_basis") if include_targets else None
                if original_basis:
                    for rule in await api.store.list_permissions(item["task_id"]):
                        if original_basis.endswith(rule["path"]):
                            item["rule_ref"] = {"task_id": item["task_id"], "permission_id": rule["id"]}
                            break
        await api.store.insert_admin_audit(principal.subject, "denied_view", "denied",
                                         result="targets" if include_targets else "redacted")
        return result

    @router.post("/denied/{audit_id}/resolve")
    async def resolve_denied(audit_id: int, req: ResolveDenied,
                             x_agentguard_token: str | None = Header(None)):
        principal = api._check_auth(x_agentguard_token)
        async with aiosqlite.connect(api.store.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            if await (await db.execute("SELECT 1 FROM denied_resolutions WHERE audit_id=?", (audit_id,))).fetchone():
                raise HTTPException(409, "E_ALREADY_RESOLVED")
            row = await (await db.execute("SELECT * FROM audit_log WHERE id=? AND verdict='block'", (audit_id,))).fetchone()
            if not row:
                raise HTTPException(404, "denied operation not found")
            auth_id = None
            if req.action == "allow":
                payload = json.loads(row["payload"] or "{}")
                binding = await (await db.execute("SELECT task_id FROM session_bindings WHERE session_id=?", (row["session_id"],))).fetchone()
                if not binding or (row["task_id"] and binding[0] != row["task_id"]):
                    raise HTTPException(409, "E_SESSION_BINDING_CHANGED")
                operation = payload.get("operation")
                if operation not in {"read", "write"} or not payload.get("path"):
                    raise HTTPException(422, "该记录不可直接放行，请先修正配置或风险原因")
                # Resolve in the same transaction as the decision to avoid a task-rebind race.
                task = await (await db.execute("SELECT * FROM tasks WHERE task_id=?", (binding[0],))).fetchone()
                if not task:
                    raise HTTPException(404, "task not found")
                ctx = PathContext(normalize_os_family(task["client_os"]) or "", task["workspace_root"] or task["work_dir"])
                if ctx.os_family not in {"windows", "posix"}:
                    raise HTTPException(422, "E_PATH_CONTEXT_REQUIRED")
                target = canonicalize(payload["path"], ctx)
                root = canonicalize(task["work_dir"], ctx)
                if target.error_code or target.unresolved or root.error_code or not is_within(target.identity, root.identity):
                    raise HTTPException(422, "E_POLICY_RESTRICTED")
                now = time.time()
                cur = await db.execute(
                    "INSERT INTO task_authorizations(task_id,path,session_id,operation,source,reason,granted_at,"
                    "confirmed,confirmed_by,confirmed_at,path_canonical,canonical_status,client_os,workspace_root,"
                    "confirmation_provenance,confirmed_by_principal,one_time,decision,expires_at,grant_scope) "
                    "VALUES(?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,'confirmed',?,?)",
                    (binding[0], payload["path"], row["session_id"] if req.scope in {"once", "session"} else None,
                     operation, "user", f"用户放行拒绝记录 #{audit_id}", now, principal.subject, now,
                     target.identity, "ok", ctx.os_family, ctx.workspace_root, "denied_resolution", principal.subject,
                     int(req.scope == "once"), now + 120 if req.scope == "once" else None, req.scope))
                auth_id = cur.lastrowid
            await db.execute("INSERT INTO denied_resolutions VALUES(?,?,?,?,?,?)",
                             (audit_id, req.action, req.scope, auth_id, principal.subject, time.time()))
            await db.execute("INSERT INTO admin_audit(principal,action,target,result,at) VALUES(?,?,?,?,?)",
                             (principal.subject, "denied_resolve", str(audit_id),
                              f"{req.action}:{req.scope}", time.time()))
            await db.commit()
        return {"ok": True, "auth_id": auth_id, "scope": req.scope}

    @router.get("/session-permissions")
    async def session_permissions(x_agentguard_token: str | None = Header(None)):
        principal = reader(x_agentguard_token)
        clause, params = visible(principal)
        bindings = await rows(f"SELECT b.* FROM session_bindings b WHERE {clause}", params)
        for binding in bindings:
            binding["permissions"] = await api.store.list_permissions(binding["task_id"])
            binding["authorizations"] = await api.store.list_authorizations(binding["task_id"])
            binding["authorizations"] = [a for a in binding["authorizations"]
                                          if a.get("session_id") in (None, binding["session_id"])]
            if "admin" not in principal.roles:
                binding["workspace_root"] = "<已脱敏>"
                for rule in binding["permissions"]:
                    rule["path"] = "<已脱敏>"
                for grant in binding["authorizations"]:
                    for key in ("path", "path_canonical", "workspace_root", "reason"):
                        grant.pop(key, None)
        await api.store.insert_admin_audit(principal.subject, "permissions_view", "sessions")
        return bindings

    @router.post("/tasks/{task_id}/authorizations/{auth_id}/revoke")
    async def revoke_authorization(task_id: str, auth_id: int, x_agentguard_token: str | None = Header(None)):
        principal = api._check_auth(x_agentguard_token)
        async with aiosqlite.connect(api.store.db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                "UPDATE task_authorizations SET confirmed=0,decision='cancelled' "
                "WHERE id=? AND task_id=? AND consumed_at IS NULL "
                "AND (decision='confirmed' OR (decision IS NULL AND confirmed=1))",
                (auth_id, task_id))
            if not cur.rowcount:
                raise HTTPException(409, "E_ALREADY_RESOLVED")
            await db.execute("INSERT INTO admin_audit(principal,action,target,result,at) VALUES(?,?,?,?,?)",
                             (principal.subject, "authorization_revoked", str(auth_id), "ok", time.time()))
            await db.commit()
        return {"ok": True}

    @router.get("/command-records")
    async def command_records(limit: int = Query(100, ge=1, le=500), x_agentguard_token: str | None = Header(None)):
        principal = reader(x_agentguard_token)
        clause, params = visible(principal)
        records = await rows(
            "SELECT a.id,a.session_id,a.timestamp,a.payload FROM audit_log a "
            "LEFT JOIN session_bindings b ON b.session_id=a.session_id "
            f"WHERE a.type='agent_status' AND json_extract(a.payload,'$.category')='command_guard' AND {clause} "
            "ORDER BY a.id DESC LIMIT ?", (*params, limit))
        return [{**{k: row[k] for k in ('id', 'session_id', 'timestamp')},
                 **{k: json.loads(row['payload']).get(k) for k in ('tool', 'managed', 'decision', 'risk_tokens', 'notice_policy')}}
                for row in records]

    # T05（权限建议）依赖 AuthorizeBody.connection_id 与 HubManager.binding_connection，
    # 尚未实现；默认不挂载，避免 T19 接入暴露 500 的未完成接口（P2）。
    if include_suggestions:
        @router.post("/suggestions")
        async def suggest(req: api.AuthorizeBody, x_agentguard_token: str | None = Header(None)):
            principal = api._check_auth(x_agentguard_token, roles=("exec", "admin"))
            if not req.session_id:
                raise HTTPException(422, "session_id required")
            await api._check_session_scope(principal, req.session_id)
            if "admin" not in principal.roles:
                connection = (api.hub.binding_connection(req.connection_id, principal)
                              if req.connection_id else None)
                if not connection or req.session_id not in connection["sessions"]:
                    raise HTTPException(403, "E_SESSION_SCOPE")
            binding = await api.store.get_binding(req.session_id)
            if not binding:
                raise HTTPException(422, "E_UNBOUND_SESSION")
            await canonical_target(binding["task_id"], req.path)
            return await api.authorize(binding["task_id"], req, x_agentguard_token)

    @router.post("/automatic-boundaries")
    async def create_boundary(req: BoundaryBody, x_agentguard_token: str | None = Header(None)):
        principal = api._check_auth(x_agentguard_token)
        _, _, target = await canonical_target(req.task_id, req.path)
        async with aiosqlite.connect(api.store.db_path) as db:
            cur = await db.execute(
                "INSERT INTO automatic_boundaries(task_id,path,operation,max_uses,expires_at,principal) VALUES(?,?,?,?,?,?)",
                (req.task_id, target.identity, req.operation, req.max_uses, time.time() + req.ttl_seconds, principal.subject))
            await db.commit()
        await api.store.insert_admin_audit(principal.subject, "boundary_created", str(cur.lastrowid))
        return {"id": cur.lastrowid}

    @router.get("/automatic-boundaries")
    async def list_boundaries(x_agentguard_token: str | None = Header(None)):
        api._check_auth(x_agentguard_token)
        return await rows("SELECT * FROM automatic_boundaries ORDER BY id DESC")

    @router.delete("/automatic-boundaries/{boundary_id}")
    async def revoke_boundary(boundary_id: int, x_agentguard_token: str | None = Header(None)):
        principal = api._check_auth(x_agentguard_token)
        async with aiosqlite.connect(api.store.db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute("UPDATE automatic_boundaries SET revoked=1 WHERE id=?", (boundary_id,))
            if not cur.rowcount:
                raise HTTPException(404, "boundary not found")
            await db.execute("UPDATE task_authorizations SET confirmed=0,decision='cancelled' "
                             "WHERE confirmation_provenance=? AND consumed_at IS NULL", (f"boundary:{boundary_id}",))
            await db.execute("INSERT INTO admin_audit(principal,action,target,result,at) VALUES(?,?,?,?,?)",
                             (principal.subject, "boundary_revoked", str(boundary_id), "ok", time.time()))
            await db.commit()
        return {"ok": True}

    return router
