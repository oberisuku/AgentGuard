"""Review agent suggestions and manage task-owned automation boundaries."""
from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .audit import mark_authorization_confirmed
from .pathutil import PathContext, canonicalize, is_within, resolve_path_context
from .permission import PermissionService
from .permission_reviews import READ_ROLES, binding_for, file_target, one, page, page_predicates, review_audit, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_boundaries (
    task_id TEXT PRIMARY KEY, path TEXT NOT NULL, path_canonical TEXT NOT NULL,
    operation TEXT NOT NULL CHECK(operation IN ('read','write')), decided_by TEXT NOT NULL,
    decided_at REAL NOT NULL
);
"""

AUTO_LIMIT = 10
AUTO_WINDOW = 60
OUTSIDE = 'E_SUGGESTION_OUT_OF_SCOPE'
STATUS = """CASE WHEN suggestion_state IS NOT NULL THEN suggestion_state
                 WHEN confirmed=1 THEN 'confirmed' ELSE 'pending' END"""


class BoundaryBody(BaseModel):
    enabled: bool = True
    path: str = Field(default='', max_length=4096)
    operation: Literal['read', 'write'] = 'read'


class SuggestionDecision(BaseModel):
    action: Literal['confirm', 'reject', 'set_automation_boundary']
    boundary: BoundaryBody | None = None


async def scope_target(db, task, binding, path, operation, client_os=None, workspace_root=None):
    if (not binding or binding['task_id'] != task['task_id'] or not path
            or operation not in ('read', 'write')):
        raise HTTPException(422, OUTSIDE)
    try:
        return await file_target(db, binding, path, client_os, workspace_root)
    except HTTPException as exc:
        raise HTTPException(422, OUTSIDE) from exc


async def baseline(db, task_id, session_id, target, ctx, operation):
    async with db.execute('SELECT * FROM task_permissions WHERE task_id=? ORDER BY id', (task_id,)) as rows:
        rules = await rows.fetchall()
    return PermissionService.resolve(operation, target.identity, rules, [], task_id, session_id, path_ctx=ctx)


async def submit_suggestion(store, task, req, principal):
    """Keep the legacy pending row shape; only scoped, reasoned suggestions can auto-confirm."""
    async with transaction(store, write=True) as db:
        task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (task['task_id'],))
        if not task:
            raise HTTPException(404, 'task not found')
        binding = await binding_for(db, req.session_id) if req.session_id else None
        if binding and (binding['task_id'] != task['task_id']
                        or ('admin' not in principal.roles and binding['principal'] != principal.subject)):
            raise HTTPException(422, OUTSIDE)
        ctx = resolve_path_context(req, binding, task)
        target = None
        if isinstance(ctx, PathContext):
            target = canonicalize(req.path, ctx)
            root = canonicalize(task['work_dir'], ctx)
            if target.error_code or not is_within(target.identity, root.identity):
                raise HTTPException(422, OUTSIDE)
        if req.operation not in ('read', 'write'):
            raise HTTPException(422, OUTSIDE)

        boundary = await one(db, 'SELECT * FROM automation_boundaries WHERE task_id=?', (task['task_id'],))
        automatic = False
        if boundary and target and binding and req.reason.strip():
            applies = boundary['operation'] == req.operation and is_within(target.identity, boundary['path_canonical'])
            if applies:
                current = await baseline(db, task['task_id'], req.session_id, target, ctx, req.operation)
                recent = await one(db, 'SELECT count(*) AS total FROM task_authorizations WHERE task_id=? '
                                   "AND confirmation_provenance='automation_boundary' AND confirmed_at>?",
                                   (task['task_id'], time.time() - AUTO_WINDOW))
                automatic = (recent['total'] < AUTO_LIMIT and not current.basis.startswith('权限禁止：'))
                if not automatic and recent['total'] >= AUTO_LIMIT:
                    await review_audit(db, principal, 'suggestion_automation_limited', task['task_id'], None)
        cursor = await db.execute(
            "INSERT INTO task_authorizations(task_id,path,session_id,operation,source,reason,granted_at,"
            "path_canonical,canonical_status,client_os,workspace_root,grant_scope) "
            "VALUES(?,?,?,?,'agent_suggestion',?,?,?,?,?,?,?)",
            (task['task_id'], req.path, req.session_id, req.operation, req.reason, time.time(),
             target.identity if target else None, 'ok' if target else None,
             ctx.os_family if target else None, ctx.workspace_root if target else None,
             'session' if target and binding else None),
        )
        auth_id = cursor.lastrowid
        if automatic:
            actor = boundary['decided_by']
            await mark_authorization_confirmed(db, auth_id, actor, actor, 'automation_boundary', False)
            await review_audit(db, principal, 'suggestion_auto_confirm', auth_id, 'session')
        return {'ok': True, 'task_id': task['task_id'], 'path': req.path, 'source': 'agent_suggestion',
                'auth_id': auth_id, 'path_canonical': target.identity if target else None,
                'status': 'confirmed' if automatic else 'pending'}


async def save_boundary(db, task, body, principal):
    existing = await one(db, 'SELECT * FROM automation_boundaries WHERE task_id=?', (task['task_id'],))
    if body.enabled:
        context = resolve_path_context(None, None, task)
        if not isinstance(context, PathContext) or not body.path.strip() or any(c in body.path for c in '*?'):
            raise HTTPException(422, OUTSIDE)
        folder = canonicalize(body.path, context)
        root = canonicalize(task['work_dir'], context)
        if not is_within(folder.identity, root.identity):
            raise HTTPException(422, OUTSIDE)
        if existing and (existing['path_canonical'], existing['operation']) == (folder.identity, body.operation):
            return {'enabled': True, **existing}

    if existing:
        await db.execute("UPDATE task_authorizations SET confirmed=0,suggestion_state='revoked' "
                         "WHERE task_id=? AND confirmation_provenance='automation_boundary' AND confirmed=1",
                         (task['task_id'],))
    if not body.enabled:
        await db.execute('DELETE FROM automation_boundaries WHERE task_id=?', (task['task_id'],))
        if existing:
            await review_audit(db, principal, 'automation_boundary_revoke', task['task_id'], None)
        return {'enabled': False}
    await db.execute('INSERT OR REPLACE INTO automation_boundaries VALUES(?,?,?,?,?,?)',
                     (task['task_id'], folder.path, folder.identity, body.operation, principal.subject, time.time()))
    await review_audit(db, principal, 'automation_boundary_set', task['task_id'], body.operation)
    return {'enabled': True, **await one(db, 'SELECT * FROM automation_boundaries WHERE task_id=?', (task['task_id'],))}


def public_suggestion(row):
    return {'suggestion_id': row['id'], 'task_id': row['task_id'], 'session_id': row['session_id'],
            'path': row['path'], 'operation': row['operation'], 'reason': row['reason'], 'status': row['status'],
            'created_at': row['granted_at'], 'decided_by': row['confirmed_by'], 'decided_at': row['confirmed_at'],
            'provenance': row['confirmation_provenance']}


def build_suggestions_router(get_store, authenticate):
    router = APIRouter()

    @router.get('/suggestions')
    async def list_suggestions(status: Literal['pending', 'confirmed', 'rejected', 'revoked', 'all'] = 'pending',
                               task_id: str | None = None, session_id: str | None = None,
                               limit: int = Query(50, ge=1, le=100), cursor: int | None = Query(None, ge=1),
                               x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        clauses, args = page_predicates(principal, session_id, task_id, cursor, 'a')
        if status != 'all':
            clauses += f' AND ({STATUS})=?'
            args.append(status)
        async with transaction(get_store()) as db:
            return await page(db, f"SELECT a.*,({STATUS}) AS status FROM task_authorizations a "
                              "WHERE a.source='agent_suggestion'" + clauses + ' ORDER BY a.id DESC LIMIT ?',
                              args, limit, public_suggestion)

    @router.post('/suggestions/{suggestion_id}/decide')
    async def decide(suggestion_id: int, req: SuggestionDecision, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, ('admin',))
        async with transaction(get_store(), write=True) as db:
            query = f"SELECT *,({STATUS}) AS status FROM task_authorizations WHERE id=? AND source='agent_suggestion'"
            row = await one(db, query, (suggestion_id,))
            if not row:
                raise HTTPException(404, 'suggestion not found')
            if row['status'] != 'pending':
                raise HTTPException(409, 'E_ALREADY_RESOLVED')
            if req.action == 'reject':
                await db.execute("UPDATE task_authorizations SET suggestion_state='rejected',confirmed_by=?,confirmed_at=? "
                                 "WHERE id=?", (principal.subject, time.time(), suggestion_id))
            else:
                task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (row['task_id'],))
                binding = await binding_for(db, row['session_id']) if row['session_id'] else None
                target, ctx = await scope_target(db, task, binding, row['path'], row['operation'],
                                                 row['client_os'], row['workspace_root'])
                current = await baseline(db, row['task_id'], row['session_id'], target, ctx, row['operation'])
                if current.basis.startswith('权限禁止：'):
                    raise HTTPException(422, OUTSIDE)
                if req.action == 'set_automation_boundary':
                    if not req.boundary or not req.boundary.enabled or req.boundary.operation != row['operation']:
                        raise HTTPException(422, OUTSIDE)
                    boundary = await save_boundary(db, task, req.boundary, principal)
                    if not is_within(target.identity, boundary['path_canonical']):
                        raise HTTPException(422, OUTSIDE)
                await db.execute("UPDATE task_authorizations SET path_canonical=?,canonical_status='ok',"
                                 "client_os=?,workspace_root=?,grant_scope='session' WHERE id=?",
                                 (target.identity, ctx.os_family, ctx.workspace_root, suggestion_id))
                if not await mark_authorization_confirmed(db, suggestion_id, principal.subject,
                                                          principal.subject, 'endpoint', False):
                    raise HTTPException(409, 'E_ALREADY_RESOLVED')
            await review_audit(db, principal, 'suggestion_' + req.action, suggestion_id, 'session')
            return public_suggestion(await one(db, query, (suggestion_id,)))

    @router.get('/tasks/{task_id}/automation-boundary')
    async def get_boundary(task_id: str, x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token, ('admin',))
        async with transaction(get_store()) as db:
            if not await one(db, 'SELECT task_id FROM tasks WHERE task_id=?', (task_id,)):
                raise HTTPException(404, 'task not found')
            row = await one(db, 'SELECT * FROM automation_boundaries WHERE task_id=?', (task_id,))
            return {'enabled': True, **row} if row else {'enabled': False}

    @router.put('/tasks/{task_id}/automation-boundary')
    async def put_boundary(task_id: str, body: BoundaryBody, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, ('admin',))
        async with transaction(get_store(), write=True) as db:
            task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (task_id,))
            if not task:
                raise HTTPException(404, 'task not found')
            return await save_boundary(db, task, body, principal)

    return router
