"""Review observed default decisions and apply explicitly confirmed preferences."""
from __future__ import annotations

import time
from typing import Literal

import aiosqlite
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .permission_reviews import READ_ROLES, Scope, audit_json, binding_for, denied_payload, file_target, one
from .permission_reviews import page, page_predicates, review_audit, scoped_read, target_label, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_ref INTEGER NOT NULL UNIQUE,
    task_id TEXT NOT NULL, session_id TEXT NOT NULL, path_canonical TEXT, operation TEXT,
    basis TEXT NOT NULL, default_behavior TEXT NOT NULL, choice TEXT NOT NULL,
    behavior TEXT NOT NULL, scope TEXT NOT NULL, decided_by TEXT NOT NULL,
    decided_at REAL NOT NULL, consumed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_preferences_target ON preferences(task_id,path_canonical,operation);
"""

CONFLICT = 'E_PREFERENCE_CONFLICT'
FILE_DEFAULT = """(a.permission_basis LIKE '权限放行（%' OR a.permission_basis LIKE '权限禁止：%'
                   OR a.permission_basis LIKE '无匹配权限规则%')"""
def default_target_key(alias):
    return f"""CASE WHEN {alias}.permission_basis LIKE '无匹配权限规则%'
        THEN json_array(({audit_json(alias, 'path')}),coalesce(({audit_json(alias, 'operation')}),'write')) END"""
PENDING = f"""WITH hits AS (
    SELECT a.*, row_number() OVER (
        PARTITION BY a.task_id,a.permission_basis,{default_target_key('a')} ORDER BY a.id
    ) AS first_hit
    FROM audit_log a JOIN session_bindings b ON b.session_id=a.session_id AND b.task_id=a.task_id
    WHERE a.default_hit=1 AND a.verdict IN ('ok','block') AND {FILE_DEFAULT}
    AND (a.principal IS NULL OR a.principal=b.principal)
    AND (a.verdict='block' OR ({audit_json('a', 'call_id')}) IS NULL OR EXISTS (
        SELECT 1 FROM events e
        WHERE e.session_id=a.session_id AND e.agent=a.agent AND e.type='tool_result'
        AND (CASE WHEN json_valid(e.event_id) THEN json_extract(e.event_id,'$[0]') END)=({audit_json('a', 'call_id')})
    ))
)
SELECT a.* FROM hits a
WHERE a.first_hit=1 AND NOT EXISTS(
    SELECT 1 FROM preferences p JOIN audit_log seen ON seen.id=p.rule_ref
    WHERE p.task_id=a.task_id AND p.basis=a.permission_basis
      AND ({default_target_key('seen')}) IS ({default_target_key('a')})
)"""

class PreferenceBody(BaseModel):
    rule_ref: int = Field(gt=0)
    default_behavior: Literal['allow', 'deny']
    choice: Literal['keep', 'to_allow', 'to_deny', 'once']
    scope: Scope | None = None


def default_behavior(basis):
    return 'allow' if basis.startswith('权限放行（') else 'deny'


def pending_item(row):
    payload = denied_payload(row)
    return {'rule_ref': row['id'], 'task_id': row['task_id'], 'session_id': row['session_id'],
            'agent': row['agent'], 'operation': payload.get('operation', 'write'),
            'target': target_label(payload.get('path')), 'default_behavior': default_behavior(row['permission_basis']),
            'status': 'pending', 'occurred_at': row['timestamp'],
            'can_allow': not row['permission_basis'].startswith('权限禁止：')}


def public_preference(row):
    return {key: row[key] for key in ('rule_ref', 'task_id', 'session_id', 'operation', 'default_behavior',
                                     'choice', 'behavior', 'scope', 'decided_by', 'decided_at', 'consumed_at')}


async def effective_preference(store, task_id, session_id, target, operation, baseline, *, permit_request):
    if not baseline.default_hit:
        return None
    async with aiosqlite.connect(store.db_path) as db:
        db.row_factory = aiosqlite.Row
        row = await one(db, """SELECT id,behavior,scope FROM preferences
            WHERE task_id=? AND path_canonical=? AND operation=? AND basis=?
            AND choice<>'keep' AND consumed_at IS NULL
            AND (scope IN ('task','long') OR session_id=?)
            AND (scope<>'once' OR ?=1)
            ORDER BY CASE scope WHEN 'once' THEN 0 WHEN 'session' THEN 1 ELSE 2 END, id DESC LIMIT 1""",
                        (task_id, target, operation, baseline.basis, session_id, int(permit_request)))
    return row


def build_preferences_router(get_store, authenticate):
    router = APIRouter()

    async def read_pending(principal, session_id, limit, cursor):
        async with transaction(get_store()) as db:
            if session_id:
                await scoped_read(db, principal, session_id)
            clauses, args = page_predicates(principal, session_id, None, cursor, 'a')
            return await page(db, PENDING + clauses + ' ORDER BY a.id DESC LIMIT ?',
                              args, limit, pending_item)

    @router.get('/preferences/pending')
    async def pending(session_id: str | None = None, limit: int = Query(50, ge=1, le=100),
                      cursor: int | None = Query(None, ge=1), x_agentguard_token: str | None = Header(None)):
        return await read_pending(authenticate(x_agentguard_token, READ_ROLES), session_id, limit, cursor)

    @router.get('/notifications')
    async def notifications(type: Literal['preference', 'command'], session_id: str | None = None,
                            limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
                            after_id: int | None = Query(None, ge=0),
                            x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        if type == 'preference':
            return await read_pending(principal, session_id, limit, cursor)
        if cursor is not None and after_id is not None:
            raise HTTPException(422, 'E_NOTIFICATION_CURSOR')
        from .command_notifications import list_commands
        from .policy import read_policy
        async with transaction(get_store()) as db:
            policy = await read_policy(db)
        return await list_commands(get_store(), principal, session_id, limit, cursor, after_id, policy)

    @router.get('/preferences')
    async def history(limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
                      x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        clauses, args = page_predicates(principal, None, None, cursor, 'a')
        async with transaction(get_store()) as db:
            return await page(db, 'SELECT a.* FROM preferences a WHERE 1=1' + clauses + ' ORDER BY a.id DESC LIMIT ?',
                              args, limit, public_preference)

    @router.post('/preferences')
    async def decide(req: PreferenceBody, x_agentguard_token: str | None = Header(None)):
        from .permission import PermissionService

        principal = authenticate(x_agentguard_token, ('admin',))
        async with transaction(get_store(), write=True) as db:
            if await one(db, 'SELECT id FROM preferences WHERE rule_ref=?', (req.rule_ref,)):
                raise HTTPException(409, 'E_ALREADY_RESOLVED')
            row = await one(db, PENDING + ' AND a.id=?', (req.rule_ref,))
            if not row:
                raise HTTPException(404, 'preference reminder not found')
            basis = row['permission_basis']
            behavior = default_behavior(basis)
            if behavior != req.default_behavior:
                raise HTTPException(409, CONFLICT)
            chosen = ('deny' if behavior == 'allow' else 'allow') if req.choice == 'once' else {
                'to_allow': 'allow', 'to_deny': 'deny', 'keep': behavior,
            }[req.choice]
            scope = 'once' if req.choice == 'once' else req.scope or 'session'
            if req.choice not in ('once', 'keep') and scope == 'once':
                raise HTTPException(422, 'E_PREFERENCE_SCOPE')
            payload = denied_payload(row)
            operation = payload.get('operation', 'write')
            path = None
            if chosen != behavior:
                binding = await binding_for(db, row['session_id'])
                try:
                    path, ctx = await file_target(db, binding, payload.get('path'), payload.get('client_os'),
                                                  payload.get('workspace_root'))
                except HTTPException as exc:
                    raise HTTPException(409, CONFLICT) from exc
                async with db.execute('SELECT * FROM task_permissions WHERE task_id=? ORDER BY id',
                                      (row['task_id'],)) as rules:
                    perms = await rules.fetchall()
                async with db.execute('SELECT * FROM task_authorizations WHERE task_id=? ORDER BY id',
                                      (row['task_id'],)) as grants:
                    auths = [dict(grant) for grant in await grants.fetchall()]
                current = PermissionService.resolve(operation, path.identity, perms, auths, row['task_id'],
                                                    row['session_id'], path_ctx=ctx, permit_request=True)
                if (operation not in ('read', 'write') or current.basis != basis
                        or (chosen == 'allow' and basis.startswith('权限禁止：'))):
                    raise HTTPException(409, CONFLICT)
            await db.execute("""INSERT INTO preferences(rule_ref,task_id,session_id,path_canonical,operation,basis,
                default_behavior,choice,behavior,scope,decided_by,decided_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (req.rule_ref, row['task_id'], row['session_id'], path.identity if path else None,
                              operation, basis, behavior, req.choice, chosen, scope, principal.subject, time.time()))
            await review_audit(db, principal, 'preference_confirm', req.rule_ref, scope)
            return public_preference(await one(db, 'SELECT * FROM preferences WHERE rule_ref=?', (req.rule_ref,)))

    return router
