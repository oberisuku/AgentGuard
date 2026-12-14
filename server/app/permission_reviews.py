"""Operator decisions for file approval requests and reviewed denials."""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import asynccontextmanager
from typing import Literal

import aiosqlite
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .audit import mark_authorization_confirmed
from .pathutil import PathContext, canonicalize, is_within, resolve_path_context


SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL, task_id TEXT NOT NULL, principal TEXT,
    agent TEXT NOT NULL, tool TEXT NOT NULL, operation TEXT NOT NULL,
    path TEXT NOT NULL, path_canonical TEXT NOT NULL, client_os TEXT NOT NULL, workspace_root TEXT,
    state TEXT NOT NULL DEFAULT 'Waiting'
        CHECK(state IN ('Waiting','Approved','Rejected','Cancelled','Expired')),
    created_at REAL NOT NULL, expires_at REAL NOT NULL,
    scope TEXT, decided_by TEXT, decided_at REAL, decision_reason TEXT, auth_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_approval_pending ON approvals(state,expires_at,id);
CREATE INDEX IF NOT EXISTS idx_approval_authorization ON approvals(auth_id) WHERE auth_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS denied_resolutions (
    denied_id INTEGER PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('released','ignored')),
    scope TEXT, reason TEXT, decided_by TEXT NOT NULL, decided_at REAL NOT NULL,
    auth_id INTEGER
);
"""

Scope = Literal['once', 'session', 'task', 'long']
READ_ROLES = ('admin', 'exec', 'reader')
APPROVAL_TTL_SECONDS = 120


class ResolveBody(BaseModel):
    reason: str = Field(default='', max_length=1000)


class ReleaseBody(ResolveBody):
    scope: Scope
    confirmed_by: str = Field(default='', max_length=120)


class ApprovalBody(ResolveBody):
    action: Literal['approve', 'reject', 'reject_with_reason', 'cancel']
    scope: Scope = 'once'
    confirmed_by: str = Field(default='', max_length=120)


@asynccontextmanager
async def transaction(store, *, write=False):
    async with aiosqlite.connect(store.db_path) as db:
        db.row_factory = aiosqlite.Row
        await db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield db
        await db.commit()


async def one(db, sql, args=()):
    async with db.execute(sql, args) as cursor:
        row = await cursor.fetchone()
    return dict(row) if row else None


async def binding_for(db, session_id):
    return await one(db, 'SELECT * FROM session_bindings WHERE session_id=?', (session_id,))


async def scoped_read(db, principal, session_id):
    if 'admin' not in principal.roles:
        binding = await binding_for(db, session_id)
        if not binding or binding['principal'] != principal.subject:
            raise HTTPException(403, 'E_SESSION_SCOPE')


def operator_for(principal, confirmed_by):
    label = confirmed_by.strip()
    if principal.auth_mode == 'split':
        if label and label != principal.subject:
            raise HTTPException(400, 'E_CONFIRMED_BY_MISMATCH')
        return principal.subject, principal.subject, 'endpoint'
    return label or principal.subject, None, 'legacy_body' if label else 'legacy_token'


def target_label(path):
    if not isinstance(path, str) or not path:
        return None
    return '目标 #' + hashlib.sha256(path.encode('utf-8')).hexdigest()[:12]


async def file_target(db, binding, path, client_os=None, workspace_root=None):
    if not binding or not isinstance(path, str) or not path:
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (binding['task_id'],))
    if not task:
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    context = resolve_path_context(
        {'client_os': client_os, 'workspace_root': workspace_root}, binding, task,
    )
    if not isinstance(context, PathContext):
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    target = canonicalize(path, context)
    root = canonicalize(task['work_dir'], context)
    if (target.error_code or root.error_code or not target.identity or not root.identity
            or not is_within(target.identity, root.identity)):
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    return target, context


async def expire_approvals(db, now):
    await db.execute(
        "UPDATE approvals SET state='Expired',decided_at=? WHERE state='Waiting' AND expires_at<=?",
        (now, now),
    )
    await db.execute(
        "UPDATE approvals SET state='Cancelled',decided_at=? WHERE state='Waiting' "
        'AND NOT EXISTS(SELECT 1 FROM session_bindings b WHERE b.session_id=approvals.session_id '
        'AND b.task_id=approvals.task_id AND b.principal IS approvals.principal)', (now,),
    )


def command_identity(event, command):
    call_id = event.payload.get('call_id')
    call_id = call_id if isinstance(call_id, str) and 0 < len(call_id) <= 256 else None
    digest = event.payload.get('request_digest') or event.payload.get('args_digest')
    has_digest = (isinstance(digest, str) and len(digest) == 64
                  and all(ch in '0123456789abcdefABCDEF' for ch in digest))
    fingerprint = json.dumps([command.tool, command.policy.policy_version, command.basis, command.destructive,
                              command.parsed, command.risk_tokens, command.reported_risk_version,
                              digest.lower() if has_digest else None])
    return call_id, hashlib.sha256(fingerprint.encode('utf-8')).hexdigest(), has_digest


async def command_replay(store, event, task_id, command):
    call_id, digest, has_digest = command_identity(event, command)
    if not call_id and not has_digest:
        return None
    async with transaction(store) as db:
        return await one(db, "SELECT id,scope FROM approvals WHERE target_type='tool' AND state='Approved' "
                         'AND consumed_at IS NULL AND expires_at>? AND session_id=? AND task_id=? '
                         'AND agent=? AND tool=? AND request_digest=? '
                         "AND (call_id=? OR (has_digest=1 AND (? IS NULL OR call_id IS NULL OR scope<>'once'))) "
                         'ORDER BY CASE WHEN call_id=? THEN 0 ELSE 1 END, id DESC LIMIT 1',
                         (time.time(), event.session_id, task_id, event.agent.value, command.tool,
                          digest, call_id, call_id, call_id))


async def _approval_response(db, approval_id, expires_at, event_id):
    if event_id is not None:
        await db.execute("UPDATE operation_evidence SET approval_id=? WHERE event_id=?",
                         (approval_id, event_id))
    return {"approval_id": str(approval_id), "expires_at": expires_at}


async def request_approval(store, event, task_id, command=None, *, event_id=None):
    async with transaction(store, write=True) as db:
        now = time.time()
        binding = await binding_for(db, event.session_id)
        principal = event._principal
        if (not binding or binding['task_id'] != task_id or (
                principal and 'admin' not in principal.roles and binding['principal'] != principal.subject)):
            return None
        await expire_approvals(db, now)
        if command:
            call_id, digest, has_digest = command_identity(event, command)
            key = (event.session_id, task_id, event.agent.value, command.tool, digest, call_id)
            existing = await one(db, 'SELECT id,expires_at FROM approvals WHERE session_id=? AND task_id=? '
                                 'AND agent=? AND tool=? AND request_digest=? AND call_id IS ? '
                                 "AND target_type='tool' AND state='Waiting'", key)
            if existing:
                return await _approval_response(db, existing["id"], existing["expires_at"], event_id)
            expires = now + APPROVAL_TTL_SECONDS
            target = 'tool:' + command.tool
            reason = command.basis
            if event.payload.get('command_purpose') == 'test':
                reason += ' · 提示：客户端识别为测试命令，脚本内容及影响未核实。'
            cursor = await db.execute(
                'INSERT INTO approvals(session_id,task_id,agent,tool,request_digest,call_id,principal,'
                'path,path_canonical,operation,client_os,target_type,command_basis,has_digest,created_at,expires_at) '
                "VALUES(?,?,?,?,?,?,?,?,?,'execute','any','tool',?,?,?,?)",
                (*key, binding['principal'], target, target, reason, int(has_digest), now, expires),
            )
            return await _approval_response(db, cursor.lastrowid, expires, event_id)
        try:
            path, context = await file_target(db, binding, event.payload.get('path'),
                                              event.client_os, event.workspace_root)
        except HTTPException:
            return None
        key = (event.session_id, task_id, event.agent.value, event.payload['operation'], path.identity)
        existing = await one(db, 'SELECT id,expires_at FROM approvals WHERE session_id=? '
                             "AND task_id=? AND agent=? AND operation=? AND path_canonical=? AND state='Waiting'", key)
        if existing:
            return await _approval_response(db, existing["id"], existing["expires_at"], event_id)
        expires = now + APPROVAL_TTL_SECONDS
        cursor = await db.execute(
            'INSERT INTO approvals(session_id,task_id,agent,operation,path_canonical,path,principal,tool,'
            'client_os,workspace_root,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (*key, path.path, binding['principal'], event.payload.get('tool', ''), context.os_family,
             context.workspace_root, now, expires),
        )
        return await _approval_response(db, cursor.lastrowid, expires, event_id)


def public_approval(row):
    return {
        'approval_id': str(row['id']), 'session_id': row['session_id'], 'task_id': row['task_id'],
        'agent': row['agent'], 'tool': row['tool'], 'operation': row['operation'],
        'target_type': row['target_type'],
        'target': row['path_canonical'] if row['target_type'] == 'tool' else target_label(row['path_canonical']),
        'reason': row['command_basis'] if row['target_type'] == 'tool' else '只读规则下的写入需要批准',
        'state': row['state'], 'created_at': row['created_at'], 'expires_at': row['expires_at'],
        'scope': row['scope'], 'decided_by': row['decided_by'], 'decided_at': row['decided_at'],
        'decision_reason': row['decision_reason'],
    }


async def grant(db, *, binding, path, operation, ctx, scope, reason, actor, expires_at=None):
    """Create an exact-path authorization and confirm it inside the caller's transaction."""
    session_id = binding['session_id'] if scope in ('once', 'session') else None
    cursor = await db.execute(
        'INSERT INTO task_authorizations(task_id,path,session_id,operation,source,reason,granted_at,'
        'path_canonical,canonical_status,client_os,workspace_root,grant_scope,expires_at) '
        "VALUES(?,?,?,?,'user',?,?,?,'ok',?,?,?,?)",
        (binding['task_id'], path.path, session_id, operation, reason, time.time(), path.identity,
         ctx.os_family, ctx.workspace_root, scope, expires_at),
    )
    auth_id = cursor.lastrowid
    operator, subject, provenance = actor
    if not await mark_authorization_confirmed(db, auth_id, operator, subject, provenance,
                                              scope == 'once'):
        raise HTTPException(409, 'E_AUTHORIZATION_STATE')
    return auth_id


async def review_audit(db, principal, action, target, scope):
    await db.execute(
        "INSERT INTO admin_audit(principal,action,target,request_digest,result,at) VALUES(?,?,?,?,'ok',?)",
        (principal.subject, action, str(target), scope, time.time()),
    )


def page_predicates(principal, session_id, task_id, cursor, alias):
    clauses, args = [], []
    for column, value in (('session_id', session_id), ('task_id', task_id)):
        if value is not None:
            clauses.append(f'{alias}.{column}=?')
            args.append(value)
    if cursor is not None:
        clauses.append(f'{alias}.id<?')
        args.append(cursor)
    if 'admin' not in principal.roles:
        clauses.append(f'EXISTS(SELECT 1 FROM session_bindings b WHERE b.session_id={alias}.session_id '
                       f'AND b.task_id={alias}.task_id AND b.principal=?)')
        args.append(principal.subject)
    return ''.join(f' AND {clause}' for clause in clauses), args


async def page(db, sql, args, limit, serialize):
    async with db.execute(sql, (*args, limit + 1)) as cursor:
        rows = await cursor.fetchall()
    return {'items': [serialize(dict(row)) for row in rows[:limit]],
            'next_cursor': rows[limit - 1]['id'] if len(rows) > limit else None}


def denied_payload(row):
    try:
        payload = json.loads(row['payload'] or '{}')
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def denied_basis(row):
    basis = row['permission_basis'] or ''
    if basis.startswith('权限禁止：'):
        return '命中拒绝规则：' + target_label(basis.split('：', 1)[1])
    if row['default_hit'] and basis.startswith('无匹配权限规则'):
        return '未命中权限规则，按默认策略拒绝'
    if basis.startswith('路径越界'):
        return '目标超出任务工作区'
    if basis.startswith('未绑定任务'):
        return '会话未绑定任务'
    return '其他安全策略拒绝'


def public_denied(row):
    payload = denied_payload(row)
    basis = denied_basis(row)
    return {'denied_id': row['id'], 'session_id': row['session_id'], 'task_id': row['task_id'],
            'agent': row['agent'], 'tool': payload.get('tool'), 'operation': payload.get('operation'),
            'target': target_label(payload.get('path')), 'reason': basis, 'permission_basis': basis,
            'authorization_source': row['authorization_source'], 'status': row['status'],
            'occurred_at': row['timestamp'], 'scope': row['scope'], 'decided_by': row['decided_by']}


DENIAL_QUERY = ("SELECT a.*,coalesce(r.status,'pending') AS status,r.scope,r.decided_by "
                'FROM audit_log a LEFT JOIN denied_resolutions r ON r.denied_id=a.id '
                "WHERE a.verdict='block'")


def audit_json(alias, key):
    return f"CASE WHEN json_valid({alias}.payload) THEN json_extract({alias}.payload,'$.{key}') END"


def denial_pair(observation, permit):
    observed_path = audit_json(observation, 'path')
    observed_call = audit_json(observation, 'call_id')
    permit_call = audit_json(permit, 'call_id')
    # Legacy observations can carry a call ID even when the permit frame did not forward it.
    return f"""(
        {observation}.verdict='block' AND {permit}.verdict='block'
        AND {observation}.type='tool_pre_execute' AND {permit}.type='tool_pre_execute'
        AND {observation}.session_id={permit}.session_id AND {observation}.agent={permit}.agent
        AND {observation}.task_id IS {permit}.task_id
        AND {observation}.permission_basis IS {permit}.permission_basis
        AND length({observed_path})>0 AND ({observed_path})=({audit_json(permit, 'path')})
        AND ({audit_json(observation, 'tool')})=({audit_json(permit, 'tool')})
        AND ({audit_json(observation, 'operation')})=({audit_json(permit, 'operation')})
        AND coalesce(({audit_json(observation, 'strict_context')}),0)=0
        AND ({audit_json(permit, 'strict_context')})=1
        AND (({observed_call}) IS NULL OR ({permit_call}) IS NULL OR ({observed_call})=({permit_call}))
        AND abs({permit}.timestamp-{observation}.timestamp)<=1
    )"""


GROUPED_DENIAL_QUERY = f"""SELECT a.*,coalesce(r.status,'pending') AS status,r.scope,r.decided_by,
    CASE WHEN {denial_pair('previous', 'a')} THEN previous.id END AS observation_id,
    CASE WHEN {denial_pair('a', 'following')} THEN following.id END AS permit_id,
    (SELECT min(rule.id) FROM task_permissions rule WHERE rule.task_id=a.task_id
        AND rule.level='deny' AND a.permission_basis LIKE '权限禁止：%'
        AND rule.path=substr(a.permission_basis,length('权限禁止：')+1)) AS rule_id,
    EXISTS(SELECT 1 FROM session_bindings b WHERE b.session_id=a.session_id
        AND b.task_id=a.task_id) AS currently_bound
    FROM audit_log a
    LEFT JOIN denied_resolutions r ON r.denied_id=a.id
    LEFT JOIN audit_log previous ON previous.id=a.id-1
    LEFT JOIN audit_log following ON following.id=a.id+1
    WHERE a.verdict='block'"""


def denial_detail_basis(row, summary):
    if summary != '其他安全策略拒绝':
        return summary
    if (row['reason'] or '').startswith('L4Behavior:'):
        basis = row['permission_basis'] or ''
        if basis == 'destructive=true' or basis.startswith('deny_tokens:'):
            return '命中 L4 高风险命令规则'
        if basis in ('out_of_list_action', 'unparsable_action', 'unknown_action'):
            return {
                'out_of_list_action': '命令工具未列入 L4 受控名单，按配置拒绝',
                'unparsable_action': 'L4 无法解析命令，按配置拒绝',
                'unknown_action': 'L4 未识别命令规则，按配置拒绝',
            }[basis]
        return 'L4 行为策略拒绝，具体规则需复核'
    return '其他安全策略拒绝，具体规则需复核'


def public_denial_group(row):
    payload = denied_payload(row)
    item = public_denied(row)
    kind = 'permit' if payload.get('strict_context') is True else 'observation'
    records = [{'id': row['id'], 'type': kind}]
    if row['observation_id'] is not None:
        records.insert(0, {'id': row['observation_id'], 'type': 'observation'})
    can_release = (
        row['currently_bound'] and payload.get('operation') in ('read', 'write')
        and isinstance(payload.get('path'), str) and bool(payload['path'])
        and (row['permission_basis'] or '').startswith(('权限禁止：', '无匹配权限规则'))
    )
    basis = denial_detail_basis(row, item['permission_basis'])
    return {**item, 'reason': basis, 'permission_basis': basis, 'record_type': kind,
            'records': records, 'rule_id': row['rule_id'], 'can_release': bool(can_release)}


def build_review_router(get_store, authenticate):
    router = APIRouter()

    @router.get('/approvals/pending')
    async def pending(session_id: str | None = None, task_id: str | None = None,
                      limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
                      x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store()) as db:
            if session_id is not None:
                await scoped_read(db, principal, session_id)
            clauses, args = page_predicates(principal, session_id, task_id, cursor, 'a')
            return await page(db, "SELECT a.* FROM approvals a WHERE a.state='Waiting' AND a.expires_at>? "
                              'AND EXISTS(SELECT 1 FROM session_bindings b WHERE b.session_id=a.session_id '
                              'AND b.task_id=a.task_id AND b.principal IS a.principal)'
                              + clauses + ' ORDER BY a.id DESC LIMIT ?', (time.time(), *args), limit,
                              public_approval)

    @router.get('/approvals/{approval_id}')
    async def detail(approval_id: int, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store(), write=True) as db:
            row = await one(db, 'SELECT * FROM approvals WHERE id=?', (approval_id,))
            if not row:
                raise HTTPException(404, 'approval not found')
            await scoped_read(db, principal, row['session_id'])
            if 'admin' not in principal.roles and row['principal'] != principal.subject:
                raise HTTPException(403, 'E_SESSION_SCOPE')
            await expire_approvals(db, time.time())
            return public_approval(await one(db, 'SELECT * FROM approvals WHERE id=?', (approval_id,)))

    @router.get('/approvals/{approval_id}/target')
    async def approval_target(approval_id: int, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with transaction(get_store(), write=True) as db:
            await expire_approvals(db, time.time())
            row = await one(db, "SELECT * FROM approvals WHERE id=? AND state='Waiting'", (approval_id,))
            if not row:
                raise HTTPException(404, 'approval not pending')
            await review_audit(db, principal, 'approval_target_read', approval_id, None)
            return {**public_approval(row), 'target': row['path']}

    @router.post('/approvals/{approval_id}/decide')
    async def decide(approval_id: int, req: ApprovalBody, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        actor = operator_for(principal, req.confirmed_by)
        if req.action == 'reject_with_reason' and not req.reason.strip():
            raise HTTPException(422, 'reason is required')
        async with transaction(get_store(), write=True) as db:
            now = time.time()
            await expire_approvals(db, now)
            row = await one(db, 'SELECT * FROM approvals WHERE id=?', (approval_id,))
            if not row:
                raise HTTPException(404, 'approval not found')
            if row['state'] != 'Waiting':
                await db.commit()
                if row['state'] == 'Expired':
                    raise HTTPException(410, 'E_APPROVAL_EXPIRED')
                raise HTTPException(409, 'E_ALREADY_RESOLVED')
            state = {'approve': 'Approved', 'cancel': 'Cancelled'}.get(req.action, 'Rejected')
            scope = req.scope if state == 'Approved' else None
            auth_id = None
            if scope and row['target_type'] == 'tool' and scope != 'once' and not row['has_digest']:
                raise HTTPException(422, 'E_COMMAND_DIGEST_REQUIRED')
            if scope and row['target_type'] == 'file':
                binding = await binding_for(db, row['session_id'])
                path, ctx = await file_target(db, binding, row['path'], row['client_os'], row['workspace_root'])
                auth_id = await grant(db, binding=binding, path=path, ctx=ctx,
                                      operation=row['operation'], scope=scope, reason=req.reason, actor=actor)
            await db.execute('UPDATE approvals SET state=?,scope=?,decided_by=?,decided_at=?,'
                             'decision_reason=?,auth_id=? WHERE id=?',
                             (state, scope, actor[0], now, req.reason, auth_id, approval_id))
            await review_audit(db, principal, f'approval_{req.action}', approval_id, scope)
            return public_approval(await one(db, 'SELECT * FROM approvals WHERE id=?', (approval_id,)))

    @router.get('/denied')
    async def denied(session_id: str | None = None, task_id: str | None = None,
                     status: Literal['pending', 'released', 'ignored'] | None = None,
                     grouped: bool = False,
                     limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
                     x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store()) as db:
            if session_id is not None:
                await scoped_read(db, principal, session_id)
            clauses, args = page_predicates(principal, session_id, task_id, cursor, 'a')
            if status is not None:
                clauses += " AND coalesce(r.status,'pending')=?"
                args.append(status)
            query, serialize = DENIAL_QUERY, public_denied
            if grouped:
                query, serialize = GROUPED_DENIAL_QUERY + ' AND permit_id IS NULL', public_denial_group
            return await page(db, query + clauses + ' ORDER BY a.id DESC LIMIT ?', args, limit, serialize)

    @router.get('/denied/{denied_id}/target')
    async def denial_target(denied_id: int, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with transaction(get_store(), write=True) as db:
            row = await one(db, DENIAL_QUERY + ' AND a.id=?', (denied_id,))
            if not row or row['status'] != 'pending':
                raise HTTPException(404, 'denial not pending')
            payload = denied_payload(row)
            binding = await binding_for(db, row['session_id'])
            if (not binding or binding['task_id'] != row['task_id']
                    or payload.get('operation') not in ('read', 'write')
                    or not (row['permission_basis'] or '').startswith(('权限禁止：', '无匹配权限规则'))):
                raise HTTPException(403, 'E_POLICY_RESTRICTED')
            path, _ = await file_target(db, binding, payload.get('path'),
                                        payload.get('client_os'), payload.get('workspace_root'))
            await review_audit(db, principal, 'denied_target_read', denied_id, None)
            return {**public_denied(row), 'target': path.path}

    @router.get('/denied/{denied_id}')
    async def denied_detail(denied_id: int, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store()) as db:
            clauses, args = page_predicates(principal, None, None, None, 'a')
            query = GROUPED_DENIAL_QUERY + ' AND a.id=?' + clauses
            row = await one(db, query, (denied_id, *args))
            if not row:
                raise HTTPException(404, 'denial not found')
            if row['permit_id'] is not None:
                row = await one(db, query, (row['permit_id'], *args))
            return public_denial_group(row)

    async def resolve_denial(denied_id, req, principal, *, release):
        async with transaction(get_store(), write=True) as db:
            row = await one(db, DENIAL_QUERY + ' AND a.id=?', (denied_id,))
            if not row:
                raise HTTPException(404, 'denial not found')
            if row['status'] != 'pending':
                raise HTTPException(409, 'E_ALREADY_RESOLVED')
            scope, auth_id, operator = None, None, principal.subject
            if release:
                actor = operator_for(principal, req.confirmed_by)
                operator = actor[0]
                payload = denied_payload(row)
                binding = await binding_for(db, row['session_id'])
                basis = row['permission_basis'] or ''
                operation = payload.get('operation')
                if (not binding or binding['task_id'] != row['task_id']
                        or operation not in ('read', 'write')
                        or not basis.startswith(('权限禁止：', '无匹配权限规则'))):
                    raise HTTPException(403, 'E_POLICY_RESTRICTED')
                path, ctx = await file_target(db, binding, payload.get('path'),
                                              payload.get('client_os'), payload.get('workspace_root'))
                scope = req.scope
                auth_id = await grant(db, binding=binding, path=path, ctx=ctx, operation=operation,
                                      scope=scope, reason=req.reason, actor=actor,
                                      expires_at=time.time() + 120 if scope == 'once' else None)
            status = 'released' if release else 'ignored'
            await db.execute('INSERT INTO denied_resolutions(denied_id,status,scope,reason,decided_by,'
                             'decided_at,auth_id) VALUES(?,?,?,?,?,?,?)',
                             (denied_id, status, scope, req.reason, operator, time.time(), auth_id))
            await review_audit(db, principal, 'denied_release' if release else 'denied_ignore',
                               denied_id, scope)
            return public_denied(await one(db, DENIAL_QUERY + ' AND a.id=?', (denied_id,)))

    @router.post('/denied/{denied_id}/release')
    async def release(denied_id: int, req: ReleaseBody, x_agentguard_token: str | None = Header(None)):
        return await resolve_denial(denied_id, req, authenticate(x_agentguard_token), release=True)

    @router.post('/denied/{denied_id}/ignore')
    async def ignore(denied_id: int, req: ResolveBody | None = None,
                     x_agentguard_token: str | None = Header(None)):
        return await resolve_denial(denied_id, req or ResolveBody(),
                                    authenticate(x_agentguard_token), release=False)

    return router
