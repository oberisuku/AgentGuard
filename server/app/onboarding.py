"""Read-only checks used by the first-run setup guide."""
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from .pathutil import PathContext, canonicalize, canonicalize_pattern, is_within, resolve_path_context
from .session_view import Change, change_rule
from .permission_reviews import READ_ROLES, binding_for, one, review_audit, transaction


class RuleBody(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    level: Literal['read', 'write', 'deny']


def build_onboarding_router(get_store, authenticate):
    router = APIRouter()

    @router.get('/onboarding/check')
    async def check(task_id: str | None = None, session_id: str | None = None,
                    x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, READ_ROLES)
        missing, hints = [], []

        def need(field, hint):
            missing.append(field)
            hints.append(hint)

        async with transaction(get_store()) as db:
            binding = await binding_for(db, session_id) if session_id else None
            admin = 'admin' in principal.roles
            if binding and not admin and binding['principal'] != principal.subject:
                raise HTTPException(403, 'E_SESSION_SCOPE')
            task_id = task_id or (binding['task_id'] if binding else None)
            visible = admin or (binding and binding['task_id'] == task_id)
            task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (task_id,)) if visible else None
            if not task:
                need('task_id', '请先用管理员凭证创建任务，并在宿主的 .agentguard.json 中填写 taskId。')
            else:
                context = resolve_path_context(None, binding if binding and binding['task_id'] == task_id else None, task)
                root = canonicalize(task['work_dir'], context) if isinstance(context, PathContext) else None
                workspace = canonicalize(context.workspace_root, context) if root else None
                if not root or not workspace or not is_within(workspace.identity, root.identity):
                    need('path_context', '请核对客户端操作系统和绝对工作目录。会话工作区需要位于任务目录内。')
                async with db.execute('SELECT id,path FROM task_permissions WHERE task_id=? ORDER BY id',
                                      (task_id,)) as rows:
                    rules = await rows.fetchall()
                if not rules:
                    need('permissions', '请为任务配置至少一条路径规则。例如 reports/** 覆盖 reports 下的文件。')
                patterns = {canonicalize_pattern(r['path'], context) for r in rules} if root else set()
                for rule in rules:
                    path = rule['path']
                    if not any(char in path for char in '*?['):
                        identity = canonicalize_pattern(path, context).rstrip('/') if root else None
                        if not identity or identity + '/**' not in patterns:
                            hints.append(f"规则 #{rule['id']} 是精确路径。若该路径是目录，请使用目录/** 覆盖子文件。")
            if not binding or binding['task_id'] != task_id:
                need('session_id', '请在宿主配置 taskId 后打开对应对话，取得实际 session_id 并绑定，再重新检查。')

        return {'ok': not missing, 'missing': missing, 'hints': hints,
                'task_id': task_id if visible else None, 'session_id': session_id, 'task_exists': task is not None,
                'can_bind': 'exec' in principal.roles and (not admin or principal.auth_mode == 'single')}

    @router.post('/onboarding/tasks/{task_id}/permissions')
    async def add_rule(task_id: str, req: RuleBody, x_agentguard_token: str | None = Header(None)):
        import time

        principal = authenticate(x_agentguard_token, ('admin',))
        async with transaction(get_store(), write=True) as db:
            task = await one(db, 'SELECT * FROM tasks WHERE task_id=?', (task_id,))
            if not task:
                raise HTTPException(404, 'task not found')
            change = Change(action='add', path=req.path, level=req.level)
            result = await change_rule(db, task, None, change, principal.subject, time.time())
            rule_id = result['after']['permission_id']
            await review_audit(db, principal, 'onboarding_add_rule', rule_id, 'task')
            return {'ok': True, 'permission_id': rule_id}

    return router
