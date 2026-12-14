"""Project independent operation evidence from committed Hub events."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query

from .permission_reviews import transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS operation_evidence (
    event_id INTEGER PRIMARY KEY,
    audit_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    segment TEXT NOT NULL,
    event_type TEXT NOT NULL,
    at REAL NOT NULL,
    target TEXT,
    state TEXT,
    basis TEXT,
    approver_source TEXT,
    task_id TEXT,
    digest TEXT,
    approval_id INTEGER
);
CREATE INDEX IF NOT EXISTS operation_evidence_session
    ON operation_evidence(session_id,operation_id,event_id);
CREATE INDEX IF NOT EXISTS operation_evidence_operation
    ON operation_evidence(operation_id,event_id);
"""
OBSERVATIONS = {"tool_pre_execute", "fs_write_intent", "tool_called", "file_edited"}


def operation_identity(payload):
    for field in ("operation_id", "call_id"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip() and len(value) <= 256:
            return value
    return None


async def receipt_task(db, ev, operation_id, principal):
    """Resolve the task from the Hub's permission segment, never from a later binding."""
    runtime_id = ev.payload.get('runtime_id')
    if runtime_id is not None and not isinstance(runtime_id, str):
        return None
    # An operation can have several approval attempts. A reused ID spanning tasks
    # within one runtime cannot be attributed to either by arrival order.
    async with db.execute(
        """SELECT DISTINCT e.task_id
           FROM operation_evidence e JOIN audit_log a ON a.id=e.audit_id
           WHERE e.session_id=? AND e.operation_id=? AND e.segment='permission'
             AND a.agent=? AND a.principal IS ?
             AND CASE WHEN json_valid(a.payload)
                      THEN json_extract(a.payload,'$.runtime_id') IS ? ELSE 0 END
           LIMIT 2""",
        (ev.session_id, operation_id, ev.agent.value, principal, runtime_id),
    ) as cursor:
        matches = await cursor.fetchall()
    return matches[0][0] if len(matches) == 1 else None


async def write_evidence(db, ev, event_id, audit_id, record, *, approval_id=None, authorization_id=None):
    payload = ev.payload
    operation_id = operation_identity(payload)
    if not operation_id or payload.get("rollback") is True:
        return
    kind = ev.type.value
    target = payload.get("target") or payload.get("path_raw") or payload.get("path")
    if kind != "tool_result" and not target:
        target = payload.get("tool")
    target = target[:2048] if isinstance(target, str) and target else None
    state = basis = approver = digest = None
    task_id = record.task_id
    if ev._permit_request:
        segment = "permission"
        state = {"ok": "allow", "suspicious": "ask", "block": "deny"}[record.verdict.value]
        basis = record.permission_basis or record.reason
        approver = "user" if record.authorization_source == "user" else "rule"
    elif kind == "tool_result":
        segment = "execution"
        task_id = await receipt_task(db, ev, operation_id, record.principal)
        state = payload.get("state")
        if state not in ("success", "fail", "not_executed"):
            state = "unknown"
            if "state" not in payload and type(payload.get("ok")) is bool:
                state = "success" if payload["ok"] else "fail"
        digest = payload.get("digest") or payload.get("result_digest")
        digest = digest[:128] if isinstance(digest, str) else None
    elif kind in OBSERVATIONS:
        segment = "observation"
    else:
        return
    await db.execute(
        "INSERT INTO operation_evidence(event_id,audit_id,session_id,operation_id,segment,"
        "event_type,at,target,state,basis,approver_source,task_id,digest,approval_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,COALESCE(?,(SELECT id FROM approvals WHERE auth_id=? AND state='Approved')))",
        (event_id, audit_id, ev.session_id, operation_id, segment, kind, ev.timestamp, target,
         state, basis, approver, task_id, digest, approval_id, authorization_id),
    )


def reconcile(rows):
    segments = {name: [] for name in ("observation", "permission", "execution")}
    for row in rows:
        segments[row["segment"]].append(row)
    observations, permissions, executions = segments.values()
    permit = permissions[-1] if permissions else {}
    execution = executions[-1] if executions else {}
    state = execution.get("state", "unknown")
    decision = permit.get("state")
    approval = permit.get("approval_state")
    approval_history = {
        row["approval_id"]: {"approval_id": str(row["approval_id"]), "state": row["approval_state"],
                             "scope": row["approval_scope"], "decided_at": row["approval_decided_at"]}
        for row in permissions if row["approval_state"]
    }
    conclusion = {"success": "applied", "fail": "failed", "not_executed": "not_executed"}.get(state, "unknown")
    basis = [f"执行上报：{state}"] if executions else ["没有执行结果上报"]
    if decision:
        basis.append(f"最后一次许可：{decision}")
    if approval:
        basis.append(f"审批状态：{approval}")
    if not executions and (decision == "deny" or approval in ("Rejected", "Cancelled", "Expired")):
        conclusion = "not_executed"
    targets = {row["target"] for row in rows if row["target"]}
    mismatch = len(targets) > 1
    if mismatch:
        basis.append("观测、许可或执行结果指向不同目标")
    return {
        "operation_id": rows[0]["operation_id"],
        "session_id": rows[0]["session_id"],
        "conversation_title": rows[0]["conversation_title"],
        "at": rows[0]["at"],
        "task_id": next((row["task_id"] for row in reversed(rows) if row["task_id"]), None),
        "observation": {"present": bool(observations), "events": [
            {"type": row["event_type"], "target": row["target"], "at": row["at"],
             "event_id": row["event_id"], "audit_id": row["audit_id"]} for row in observations
        ]},
        "permission": {"present": bool(permissions), "decision": decision, "basis": permit.get("basis"),
                       "approver_source": "user" if approval in ("Approved", "Rejected") else
                       permit.get("approver_source"), "approval_state": approval,
                       "approval_id": str(permit["approval_id"]) if permit.get("approval_id") else None,
                       "approval_history": list(approval_history.values()),
                       "event_id": permit.get("event_id"), "audit_id": permit.get("audit_id")},
        "execution": {"state": state, "digest": execution.get("digest"),
                      "event_id": execution.get("event_id"), "audit_id": execution.get("audit_id")},
        "reconciliation": {"conclusion": conclusion, "basis": basis},
        "target_consistency": "mismatch" if mismatch else "consistent",
        "retry_count": max(0, len(permissions) - 1),
    }


def build_router(get_store, authenticate, check_scope):
    router = APIRouter()

    async def read_groups(principal, session_id, operation_id=None, cursor=None):
        filters = ["1=1"]
        params = []
        if session_id is not None:
            await check_scope(principal, session_id, allow_legacy_binding=False)
            filters.append("e.session_id=?")
            params.append(session_id)
        if "admin" not in principal.roles:
            filters.append("EXISTS (SELECT 1 FROM session_bindings b WHERE "
                           "b.session_id=e.session_id AND b.principal=?)")
            params.append(principal.subject)
        if operation_id is not None:
            filters.append("e.operation_id=?")
            params.append(operation_id)
        where = " AND ".join(filters)
        async with transaction(get_store()) as db:
            async with db.execute(
                f"SELECT e.*,b.conversation_title,a.state AS approval_state,a.scope AS approval_scope,"
                f"a.decided_at AS approval_decided_at FROM operation_evidence e "
                f"LEFT JOIN session_bindings b ON b.session_id=e.session_id "
                f"LEFT JOIN approvals a ON a.id=e.approval_id WHERE {where} ORDER BY e.event_id",
                params,
            ) as result:
                groups = {}
                async for row in result:
                    groups.setdefault((row["session_id"], row["operation_id"]), []).append(dict(row))
        return sorted(
            ((rows[0]["event_id"], rows) for rows in groups.values()
             if cursor is None or rows[0]["event_id"] < cursor),
            reverse=True,
        )

    @router.get("/operations")
    async def operations(
        session_id: str | None = None,
        conclusion: Literal["applied", "not_executed", "failed", "unknown"] | None = None,
        limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
        x_agentguard_token: str | None = Header(None),
    ):
        principal = authenticate(x_agentguard_token, roles=("admin", "exec", "reader"))
        page = []
        for position, rows in await read_groups(principal, session_id, cursor=cursor):
            entry = reconcile(rows)
            if conclusion is None or entry["reconciliation"]["conclusion"] == conclusion:
                if len(page) == limit:
                    return {"items": [entry for _, entry in page], "next_cursor": page[-1][0]}
                page.append((position, entry))
        return {"items": [entry for _, entry in page], "next_cursor": None}

    @router.get("/operations/{operation_id:path}")
    async def detail(operation_id: str, session_id: str | None = None,
                     x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, roles=("admin", "exec", "reader"))
        groups = await read_groups(principal, session_id, operation_id)
        if not groups:
            raise HTTPException(404, "E_OPERATION_NOT_FOUND")
        if len(groups) > 1:
            raise HTTPException(409, "E_OPERATION_SESSION_REQUIRED")
        return reconcile(groups[0][1])

    return router
