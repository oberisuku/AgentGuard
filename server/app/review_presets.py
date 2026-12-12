from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from .permission_reviews import one, review_audit, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_configuration (
    id INTEGER PRIMARY KEY CHECK (id=1), payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_review_presets (
    session_id TEXT PRIMARY KEY, preset TEXT NOT NULL
);
"""

Action = Literal['allow', 'ask', 'deny']


class Preset(BaseModel):
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,39}$')
    label: str = Field(min_length=1, max_length=40)
    risk: Action
    blacklist: Action
    readonly: bool = False


BUILTINS = (
    Preset(id='off', label='关闭', risk='allow', blacklist='allow'),
    Preset(id='minimal', label='最松', risk='allow', blacklist='allow'),
    Preset(id='relaxed', label='较松', risk='allow', blacklist='ask'),
    Preset(id='moderate', label='适中', risk='ask', blacklist='deny'),
    Preset(id='strict', label='较严', risk='deny', blacklist='deny'),
    Preset(id='readonly', label='最严', risk='deny', blacklist='deny', readonly=True),
)


class ReviewConfiguration(BaseModel):
    risk_tools: list[str] = Field(default_factory=list, max_length=200)
    blacklist_tools: list[str] | None = Field(default=None, max_length=200)
    presets: list[Preset] = Field(default_factory=list, max_length=30)

    @field_validator('risk_tools', 'blacklist_tools')
    @classmethod
    def normalize_tools(cls, values):
        if values is None:
            return None
        entries = [value.strip().lower() for value in values]
        if any(not entry or len(entry) > 128 for entry in entries):
            raise ValueError('工具名称须为 1 至 128 个字符')
        return list(dict.fromkeys(entries))

    @field_validator('presets')
    @classmethod
    def unique_presets(cls, presets):
        ids = [item.id for item in (*BUILTINS, *presets)]
        if len(ids) != len(set(ids)):
            raise ValueError('预设 ID 已存在')
        return presets


class Selection(BaseModel):
    preset: str


async def configuration(db):
    row = await one(db, 'SELECT payload FROM review_configuration WHERE id=1')
    return ReviewConfiguration.model_validate_json(row['payload']) if row else ReviewConfiguration()


async def active_review(store, session_id):
    async with transaction(store) as db:
        row = await one(db, '''SELECT b.runtime_id, s.preset
            FROM session_bindings b LEFT JOIN session_review_presets s USING (session_id)
            WHERE b.session_id=?''', (session_id,))
        if not row or (not row['runtime_id'] and not row['preset']):
            return None
        config = await configuration(db)
        preset = next((p for p in (*BUILTINS, *config.presets) if p.id == row['preset']), BUILTINS[3])
        return preset, config


def build_review_presets_router(get_store, authenticate, get_default_blacklist, coordinator, lock_timeout):
    router = APIRouter()

    @router.get('/review-presets')
    async def get_config(x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        async with transaction(get_store()) as db:
            result = (await configuration(db)).model_dump()
        if result['blacklist_tools'] is None:
            result['blacklist_tools'] = sorted(get_default_blacklist())
        return {**result, 'builtins': BUILTINS, 'default': 'moderate'}

    @router.put('/review-presets')
    async def update_config(req: ReviewConfiguration, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with transaction(get_store(), write=True) as db:
            await db.execute('''INSERT INTO review_configuration(id,payload) VALUES(1,?)
                ON CONFLICT(id) DO UPDATE SET payload=excluded.payload''', (req.model_dump_json(),))
            ids = [preset.id for preset in (*BUILTINS, *req.presets)]
            placeholders = ','.join('?' for _ in ids)
            await db.execute(f'DELETE FROM session_review_presets WHERE preset NOT IN ({placeholders})', ids)
            await db.execute("UPDATE approvals SET state='Cancelled' WHERE state='Waiting' OR (state='Approved' AND target_type='tool')")
            await review_audit(db, principal, 'review_config_updated', 'review-presets', None)
        return await get_config(x_agentguard_token)

    @router.get('/review-presets/sessions')
    async def sessions(
        focused_chat: str | None = Query(None, pattern=r'^[a-f0-9]{24}$'),
        x_agentguard_token: str | None = Header(None),
    ):
        authenticate(x_agentguard_token)
        suffix = '-' + focused_chat if focused_chat else None
        async with transaction(get_store()) as db:
            async with db.execute('''SELECT b.session_id,b.task_id,b.conversation_title,
                coalesce(s.preset,'moderate') AS preset,
                max(coalesce(b.bound_at,0),coalesce((
                    SELECT a.timestamp FROM audit_log a WHERE a.session_id=b.session_id ORDER BY a.id DESC LIMIT 1
                ),0)) AS last_used_at
                FROM session_bindings b LEFT JOIN session_review_presets s USING (session_id)
                WHERE coalesce(b.runtime_active,1)=1 OR substr(b.session_id,-25)=?
                ORDER BY substr(b.session_id,-25)=? DESC, last_used_at DESC, b.session_id LIMIT 200''',
                                  (suffix, suffix)) as cursor:
                return [dict(row) for row in await cursor.fetchall()]

    @router.put('/review-presets/sessions/{session_id}')
    async def select(session_id: str, req: Selection, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with coordinator().lock(session_id, lock_timeout):
            async with transaction(get_store(), write=True) as db:
                if not await one(db, 'SELECT 1 FROM session_bindings WHERE session_id=?', (session_id,)):
                    raise HTTPException(404, 'E_UNBOUND_SESSION')
                config = await configuration(db)
                if req.preset not in {p.id for p in (*BUILTINS, *config.presets)}:
                    raise HTTPException(404, 'E_REVIEW_PRESET_NOT_FOUND')
                await db.execute('''INSERT INTO session_review_presets(session_id,preset) VALUES(?,?)
                    ON CONFLICT(session_id) DO UPDATE SET preset=excluded.preset''', (session_id, req.preset))
                await db.execute("UPDATE approvals SET state='Cancelled' WHERE session_id=? AND (state='Waiting' OR (state='Approved' AND target_type='tool'))", (session_id,))
                await review_audit(db, principal, 'review_preset_selected', session_id, req.preset)
        return {'preset': req.preset}

    return router
