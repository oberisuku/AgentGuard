"""Scoped presentation metadata for approval, denial and preference cards."""
import ntpath
import posixpath
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field

from .pathutil import canonicalize, is_within
from .permission_reviews import READ_ROLES, binding_for, denied_payload, file_target, one, transaction


class PresentationQuery(BaseModel):
    kind: Literal['approval', 'denial', 'preference']
    ids: list[int] = Field(max_length=100)


async def relative_target(db, payload, binding):
    if payload.get('operation') not in ('read', 'write'):
        return None
    try:
        target, context = await file_target(db, binding, payload.get('path'),
                                           payload.get('client_os'), payload.get('workspace_root'))
    except HTTPException:
        return None
    workspace = canonicalize(binding['workspace_root'] or context.workspace_root, context)
    if workspace.error_code or not is_within(target.identity, workspace.identity):
        return None
    path_module = ntpath if context.os_family == 'windows' else posixpath
    relative = path_module.relpath(target.path, workspace.path)
    return relative.replace(chr(92), '/') if context.os_family == 'windows' else relative


def build_audit_presentation_router(get_store, authenticate):
    router = APIRouter()

    @router.post('/ui/audit-context', include_in_schema=False)
    async def audit_context(req: PresentationQuery, response: Response, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        admin = 'admin' in principal.roles
        response.headers['Cache-Control'] = 'no-store'
        ids = list(dict.fromkeys(req.ids))
        if not ids:
            return {'items': {}}
        placeholders = ','.join('?' for _ in ids)
        query = {
            'approval': f'SELECT * FROM approvals WHERE id IN ({placeholders})',
            'denial': f"SELECT * FROM audit_log WHERE verdict='block' AND id IN ({placeholders})",
            'preference': f'SELECT * FROM audit_log WHERE default_hit=1 AND id IN ({placeholders})',
        }[req.kind]
        result = {}
        async with transaction(get_store()) as db:
            async with db.execute(query, ids) as cursor:
                rows = [dict(row) for row in await cursor.fetchall()]
            bindings = {}
            for row in rows:
                session = row['session_id']
                if session not in bindings:
                    bindings[session] = await binding_for(db, session)
                binding = bindings[session]
                same_binding = binding and binding['task_id'] == row['task_id'] and (
                    row['principal'] is None or binding['principal'] == row['principal'])
                if not admin and (not same_binding or principal.subject != binding['principal']):
                    continue
                payload = row if req.kind == 'approval' else denied_payload(row)
                target = await relative_target(db, payload, binding) if admin and same_binding else None
                result[row['id']] = {
                    'conversation_title': binding['conversation_title'] if same_binding else None,
                    'agent': row['agent'],
                    'relative_target': target,
                    'tool': payload.get('tool') if isinstance(payload.get('tool'), str) else None,
                    'operation': 'execute' if isinstance(payload.get('command_decision'), dict)
                    else payload.get('operation') if payload.get('operation') in ('read', 'write', 'execute') else None,
                    'occurred_at': row['created_at'] if req.kind == 'approval' else row['timestamp'],
                }
        return {'items': result}

    return router
