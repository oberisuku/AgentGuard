"""Read and administer task permission rules without changing confirmed grants."""
from __future__ import annotations

import json
import re
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from .pathutil import PathContext, canonicalize, canonicalize_pattern, is_within, resolve_path_context
from .permission_reviews import READ_ROLES, binding_for, one, scoped_read, transaction

Level = Literal['deny', 'read', 'write']
LEVEL_RANK = {'deny': 0, 'read': 1, 'write': 2}


class Change(BaseModel):
    action: Literal['add', 'narrow', 'remove']
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    level: Level | None = None
    expected_level: Level | None = None
    permission_id: int | None = Field(default=None, gt=0)


class Batch(BaseModel):
    changes: list[Change] = Field(min_length=1, max_length=100)


async def rows(db, sql, args=()):
    async with db.execute(sql, args) as cursor:
        return [dict(row) for row in await cursor.fetchall()]


def preset(row):
    return {'type': 'preset', 'permission_id': row['id'], 'path': row['path'],
            'operation': row['level'], 'scope': 'task', 'by': row['updated_by'],
            'last_changed_at': row['updated_at']}


def authorization(row):
    return {'type': 'suggestion_confirmed' if row['source'] == 'agent_suggestion' else 'user_release',
            'authorization_id': row['id'], 'path': row['path'], 'operation': row['operation'],
            'scope': row['grant_scope'] or ('once' if row['one_time'] else 'session'),
            'by': row['confirmed_by'], 'last_changed_at': row['confirmed_at'] or row['granted_at']}


def checked_rule_path(path, task, binding):
    if path is None or not path.strip():
        raise HTTPException(422, 'E_PERMISSION_PATH_REQUIRED')
    path = path.strip()
    context = resolve_path_context(None, binding, task)
    if not isinstance(context, PathContext):
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    context = PathContext(context.os_family, task['work_dir'])
    root = canonicalize(task['work_dir'], context)
    # Validate the full pattern and its literal directory prefix before admitting a glob.
    prefix = re.split(r'[*?\[]', path, maxsplit=1)[0]
    if prefix != path:
        separators = r'[/\\]' if context.os_family == 'windows' else '/'
        components = re.split(separators, path)
        if any(component == '..' for component in components):
            raise HTTPException(403, 'E_POLICY_RESTRICTED')
        separator = max(prefix.rfind('/'), prefix.rfind('\\') if context.os_family == 'windows' else -1)
        if separator < 0:
            prefix = task['work_dir']
        else:
            prefix = prefix[:separator + 1]
    target = canonicalize(prefix, context)
    has_glob = re.search(r'[*?\[]', path) is not None
    identity = canonicalize_pattern(path, context) if has_glob else target.identity
    if (root.error_code or target.error_code or not is_within(target.identity, root.identity)
            or not is_within(identity, root.identity)):
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    # Persist an absolute pattern so another session's workspace cannot retarget it.
    return identity.split('://', 1)[1], identity, context


async def change_rule(db, task, binding, change, actor, at):
    task_id = task['task_id']
    if change.action == 'add':
        if change.permission_id is not None or change.level is None:
            raise HTTPException(422, 'E_PERMISSION_CHANGE_INVALID')
        path, identity, context = checked_rule_path(change.path, task, binding)
        existing = await rows(db, 'SELECT path FROM task_permissions WHERE task_id=?', (task_id,))
        if any(canonicalize_pattern(row['path'], context) == identity for row in existing):
            raise HTTPException(409, 'E_PERMISSION_EXISTS')
        cursor = await db.execute(
            'INSERT INTO task_permissions(task_id,path,level,updated_by,updated_at) VALUES(?,?,?,?,?)',
            (task_id, path, change.level, actor, at),
        )
        return {'before': None, 'after': {'permission_id': cursor.lastrowid, 'path': path, 'level': change.level}}

    if change.permission_id is not None:
        matches = await rows(db, 'SELECT * FROM task_permissions WHERE task_id=? AND id=?',
                             (task_id, change.permission_id))
    elif change.path:
        matches = await rows(db, 'SELECT * FROM task_permissions WHERE task_id=? AND path=? ORDER BY id',
                             (task_id, change.path))
    else:
        raise HTTPException(422, 'E_PERMISSION_CHANGE_INVALID')
    if not matches:
        raise HTTPException(404, 'permission not found')
    if len(matches) != 1:
        raise HTTPException(409, 'E_PERMISSION_AMBIGUOUS')
    row = matches[0]
    before = {'permission_id': row['id'], 'path': row['path'], 'level': row['level']}
    if change.path is not None and change.path != row['path']:
        raise HTTPException(409, 'E_PERMISSION_CHANGED')
    if change.expected_level is not None and change.expected_level != row['level']:
        raise HTTPException(409, 'E_PERMISSION_CHANGED')
    if change.action == 'remove':
        await db.execute('DELETE FROM task_permissions WHERE task_id=? AND id=?', (task_id, row['id']))
        return {'before': before, 'after': None}
    if change.level is None:
        raise HTTPException(422, 'E_PERMISSION_CHANGE_INVALID')
    if LEVEL_RANK[change.level] >= LEVEL_RANK[row['level']]:
        raise HTTPException(403, 'E_POLICY_RESTRICTED')
    await db.execute('UPDATE task_permissions SET level=?,updated_by=?,updated_at=? WHERE task_id=? AND id=?',
                     (change.level, actor, at, task_id, row['id']))
    return {'before': before, 'after': {**before, 'level': change.level}}


def build_session_view_router(get_store, authenticate):
    router = APIRouter()

    @router.get('/sessions/permission-views')
    async def sessions(x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store()) as db:
            items = await rows(db, 'SELECT session_id,task_id,bound_at FROM session_bindings '
                               'WHERE (?=1 OR principal=?) ORDER BY bound_at DESC,session_id LIMIT 100',
                               (int('admin' in principal.roles), principal.subject))
        return {'items': items}

    @router.get('/sessions/{session_id}/permission-view')
    async def permission_view(session_id: str, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        async with transaction(get_store()) as db:
            await scoped_read(db, principal, session_id)
            binding = await binding_for(db, session_id)
            if not binding:
                raise HTTPException(404, 'E_UNBOUND_SESSION')
            task_id = binding['task_id']
            bound_task = await one(db, 'SELECT goal FROM tasks WHERE task_id=?', (task_id,))
            rules = await rows(db, 'SELECT * FROM task_permissions WHERE task_id=? ORDER BY id', (task_id,))
            grants = await rows(db, 'SELECT * FROM task_authorizations WHERE task_id=? AND confirmed=1 '
                                "AND consumed_at IS NULL AND (session_id=? OR grant_scope IN ('task','long')) ORDER BY id",
                                (task_id, session_id))
            latest = await one(db, "SELECT principal,at,request_digest FROM admin_audit WHERE target=? "
                               "AND action='permission_batch' AND result='ok' ORDER BY id DESC LIMIT 1", (task_id,))
        sources = [preset(row) for row in rules] + [authorization(row) for row in grants]
        last = {'by': latest['principal'], 'at': latest['at'],
                'changes': json.loads(latest['request_digest'])} if latest else None
        for source in sources:
            when = source['last_changed_at']
            if when and (last is None or when > last['at']):
                last = {'by': source['by'], 'at': when, 'changes': []}
        return {'session_id': session_id, 'task_id': task_id, 'task_goal': bound_task['goal'] if bound_task else None,
                'bound_at': binding['bound_at'], 'sources': sources, 'latest_change': last}

    async def update(task_id, changes, principal):
        async with transaction(get_store(), write=True) as db:
            task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (task_id,))
            if not task:
                raise HTTPException(404, 'task not found')
            # Task context is authoritative; use a stored binding only for legacy tasks with no OS.
            binding = None if task['client_os'] else await one(
                db, 'SELECT * FROM session_bindings WHERE task_id=? AND client_os IS NOT NULL '
                    'ORDER BY bound_at,session_id LIMIT 1', (task_id,),
            )
            now = time.time()
            delta = [await change_rule(db, task, binding, change, principal.subject, now) for change in changes]
            await db.execute("INSERT INTO admin_audit(principal,action,target,request_digest,result,at) "
                             "VALUES(?,'permission_batch',?,?,'ok',?)",
                             (principal.subject, task_id, json.dumps(delta, ensure_ascii=False), now))
        return {'ok': True, 'task_id': task_id, 'changes': delta}

    @router.post('/tasks/{task_id}/permissions/batch')
    async def batch(task_id: str, req: Batch, x_agentguard_token: str | None = Header(None)):
        return await update(task_id, req.changes, authenticate(x_agentguard_token))

    @router.delete('/tasks/{task_id}/permissions/{permission_id}')
    async def delete(task_id: str, permission_id: int, x_agentguard_token: str | None = Header(None)):
        return await update(task_id, [Change(action='remove', permission_id=permission_id)],
                            authenticate(x_agentguard_token))

    return router
