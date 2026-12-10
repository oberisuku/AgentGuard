"""Versioned command guard policy and atomic update audit."""
from __future__ import annotations

import json
import re
import time
from typing import Literal

import aiosqlite
from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator

Action = Literal['allow', 'ask', 'deny']
ReadonlyAction = Literal['ask', 'deny']
ReminderFreq = Literal['every', 'first', 'high_risk_only']

SCHEMA = """
CREATE TABLE IF NOT EXISTS command_policy (
    id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, policy_version INTEGER NOT NULL,
    updated_by TEXT, updated_at REAL
);
CREATE TABLE IF NOT EXISTS command_policy_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, principal TEXT NOT NULL, at REAL NOT NULL,
    changed_keys TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL,
    new_version INTEGER NOT NULL UNIQUE
);
"""

_WORD = re.compile(r'[a-z0-9_./+-]+(?: [a-z0-9_./+-]+)*')
_METADATA = {'policy_version', 'updated_by', 'updated_at'}
_BASE_ALLOW_TOKENS = (
    'ls', 'dir', 'cat', 'type', 'pwd', 'echo', 'head', 'tail', 'grep', 'find',
    'git status', 'git diff', 'git log',
)
_READONLY_POWERSHELL_TOKENS = (
    'get-childitem', 'get-content', 'get-location', 'get-item', 'get-itemproperty',
    'get-command', 'get-help', 'get-member', 'get-module', 'get-variable', 'get-alias',
    'get-history', 'get-date', 'get-process', 'get-service',
    'select-string', 'select-object', 'measure-object', 'test-path', 'resolve-path',
    'write-output', 'write-host', 'out-string', 'format-table', 'format-list',
    'sort-object', 'convertto-json', 'convertfrom-json',
)


class CommandPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra='forbid')

    guardCommands: StrictBool = True
    commandGuardList: tuple[str, ...] = Field(
        default=('pwsh', 'bash', 'shell', 'exec', 'run', 'command', 'terminal'), min_length=1,
    )
    deny_tokens: tuple[str, ...] = Field(default=(
        'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shred', 'shutdown',
        'reboot', 'halt', 'poweroff', 'sudo', 'su', 'runas', 'taskkill', 'kill', 'pkill',
        'iptables', 'netsh', 'reg', 'regedit', 'remove-item', 'invoke-expression', 'iex',
    ), min_length=1)
    ask_tokens: tuple[str, ...] = (
        'mv', 'cp', 'chmod', 'chown', 'curl', 'wget', 'scp', 'ssh', 'nc', 'install',
        'pip', 'npm', 'apt', 'yum',
    )
    allow_tokens: tuple[str, ...] = Field(
        default=_BASE_ALLOW_TOKENS + _READONLY_POWERSHELL_TOKENS, min_length=1,
    )
    unknown_action: Action = 'ask'
    out_of_list_action: Action = 'allow'
    readonly_task_command_action: ReadonlyAction = 'ask'
    unparsable_action: ReadonlyAction = 'ask'
    reminder_frequency: ReminderFreq = 'high_risk_only'
    risk_tokens_version: str = Field(default='dsh-risk-2026-12', min_length=1, max_length=128)
    policy_version: StrictInt = Field(default=1, ge=1)
    updated_by: str | None = None
    updated_at: float | None = None

    @field_validator('commandGuardList', 'deny_tokens', 'ask_tokens', 'allow_tokens')
    @classmethod
    def valid_words(cls, words, info):
        if len(set(words)) != len(words) or any(not _WORD.fullmatch(word) for word in words):
            raise ValueError('expected unique lowercase entries separated by single spaces')
        if info.field_name == 'commandGuardList' and any(' ' in word for word in words):
            raise ValueError('tool names cannot contain spaces')
        return words

    @field_validator('risk_tokens_version')
    @classmethod
    def valid_risk_version(cls, value):
        if not value.strip() or value != value.strip():
            raise ValueError('expected a nonempty version without surrounding whitespace')
        return value


class CommandPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    policy: CommandPolicy
    updated_by: str = Field(min_length=1, max_length=120)

    @field_validator('policy')
    @classmethod
    def require_complete_policy(cls, value):
        missing = set(CommandPolicy.model_fields) - _METADATA - value.model_fields_set
        if 'policy_version' not in value.model_fields_set:
            missing.add('policy_version')
        if missing:
            raise ValueError('missing policy fields: ' + ', '.join(sorted(missing)))
        return value


DEFAULT_POLICY = CommandPolicy()


async def initialize_policy(db):
    await db.execute('INSERT OR IGNORE INTO command_policy(id,payload,policy_version) VALUES(1,?,1)',
                     (DEFAULT_POLICY.model_dump_json(),))
    current = await read_policy(db)
    legacy_default = DEFAULT_POLICY.model_copy(update={'allow_tokens': _BASE_ALLOW_TOKENS})
    if current == legacy_default:
        updated = DEFAULT_POLICY.model_copy(update={
            'policy_version': current.policy_version + 1,
            'updated_by': 'system', 'updated_at': time.time(),
        })
        await persist_policy_update(db, current, updated, 'system')


async def read_policy(db):
    async with db.execute('SELECT payload FROM command_policy WHERE id=1') as cursor:
        row = await cursor.fetchone()
    return CommandPolicy.model_validate_json(row[0])


def policy_values(policy):
    return policy.model_dump(mode='json', exclude=_METADATA)


async def persist_policy_update(db, before, updated, principal):
    old = policy_values(before)
    new = policy_values(updated)
    keys = sorted(key for key in old if old[key] != new[key])
    cursor = await db.execute(
        'UPDATE command_policy SET payload=?,policy_version=?,updated_by=?,updated_at=? '
        'WHERE id=1 AND policy_version=?',
        (updated.model_dump_json(), updated.policy_version, updated.updated_by,
         updated.updated_at, before.policy_version),
    )
    if cursor.rowcount != 1:
        raise HTTPException(409, detail='E_POLICY_VERSION_CONFLICT')
    await db.execute(
        'INSERT INTO command_policy_audit(principal,at,changed_keys,before_json,after_json,new_version) '
        'VALUES(?,?,?,?,?,?)',
        (principal, updated.updated_at, json.dumps(keys), json.dumps({key: old[key] for key in keys}),
         json.dumps({key: new[key] for key in keys}), updated.policy_version),
    )
    await db.execute(
        "INSERT INTO admin_audit(principal,action,target,request_digest,result,at) "
        "VALUES(?,'policy_update','command-guard',?,'ok',?)",
        (principal, json.dumps({'changed_keys': keys}), updated.updated_at),
    )


class PolicyService:
    def __init__(self, get_store):
        self.store = get_store
        self._snapshot = DEFAULT_POLICY

    def current(self) -> CommandPolicy:
        return self._snapshot

    def _publish(self, policy):
        # Writers can resume in a different order after commit. Keep the latest snapshot.
        if policy.policy_version >= self._snapshot.policy_version:
            self._snapshot = policy

    async def load(self) -> CommandPolicy:
        async with aiosqlite.connect(self.store().db_path) as db:
            policy = await read_policy(db)
        self._publish(policy)
        return policy

    async def update(self, request: CommandPolicyUpdate, principal) -> CommandPolicy:
        async with aiosqlite.connect(self.store().db_path) as db:
            await db.execute('BEGIN IMMEDIATE')
            before = await read_policy(db)
            if request.policy.policy_version != before.policy_version:
                raise HTTPException(409, detail='E_POLICY_VERSION_CONFLICT')

            if policy_values(before) == policy_values(request.policy):
                return before

            now = time.time()
            author = principal.subject if principal.auth_mode == 'split' else request.updated_by
            updated = request.policy.model_copy(update={
                'policy_version': before.policy_version + 1, 'updated_by': author, 'updated_at': now,
            })
            await persist_policy_update(db, before, updated, principal.subject)
            await db.commit()
        self._publish(updated)
        return updated

    async def history(self, limit, cursor):
        where = 'WHERE id<?' if cursor is not None else ''
        params = (cursor, limit + 1) if cursor is not None else (limit + 1,)
        async with aiosqlite.connect(self.store().db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(f'SELECT * FROM command_policy_audit {where} ORDER BY id DESC LIMIT ?',
                                  params) as rows:
                page = await rows.fetchall()
        items = []
        for row in page[:limit]:
            item = dict(row)
            item['changed_keys'] = json.loads(item['changed_keys'])
            item['before'] = json.loads(item.pop('before_json'))
            item['after'] = json.loads(item.pop('after_json'))
            items.append(item)
        return {'items': items, 'next_cursor': items[-1]['id'] if len(page) > limit else None}


def build_policy_router(service, authenticate):
    router = APIRouter(prefix='/policy/command-guard')

    @router.get('', response_model=CommandPolicy)
    async def get_policy(x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token, ('admin', 'exec', 'reader'))
        return await service.load()

    @router.put('', response_model=CommandPolicy)
    async def put_policy(request: Request, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token, ('admin', 'exec', 'reader'))
        if 'admin' not in principal.roles:
            await service.store().insert_admin_audit(principal.subject, 'policy_update', 'command-guard',
                                                     result='denied', error_code='E_AUTH_FORBIDDEN')
            raise HTTPException(403, detail='E_AUTH_FORBIDDEN')
        try:
            update = CommandPolicyUpdate.model_validate_json(await request.body())
        except ValidationError as exc:
            field = '.'.join(map(str, exc.errors(include_input=False)[0]['loc'])) or 'body'
            raise HTTPException(422, detail={'code': 'E_POLICY_INVALID', 'field': field}) from exc
        return await service.update(update, principal)

    @router.get('/history')
    async def policy_history(limit: int = Query(50, ge=1, le=100),
                             cursor: int | None = Query(None, ge=1),
                             x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        return await service.history(limit, cursor)

    return router
