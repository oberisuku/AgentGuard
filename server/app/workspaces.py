"""Register workspace drafts and activate their default rules in one transaction."""
from __future__ import annotations

import hashlib
import json
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .main import BindBody, bind_session, get_store
from .pathutil import PathContext, canonicalize, normalize_os_family
from .permission_reviews import one, transaction


SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_registrations (
    id TEXT PRIMARY KEY, workspace_root TEXT NOT NULL, client_os TEXT NOT NULL, host TEXT,
    session_id TEXT NOT NULL, conversation_title TEXT, last_seen REAL NOT NULL,
    approved_at REAL
)
"""


class Registration(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    workspace_root: str = Field(min_length=1, max_length=4096)
    client_os: str = Field(min_length=1, max_length=30)
    conversation_title: str | None = Field(default=None, max_length=160)
    host: str | None = Field(default=None, max_length=250)
    runtime_id: str = Field(min_length=1, max_length=128)


router = APIRouter()


@router.post("/space/workspaces/register")
async def register(body: Registration, request: Request):
    if request.state.identity["credential_kind"] != "exec":
        raise HTTPException(403, "E_AUTH_FORBIDDEN")
    os_family = normalize_os_family(body.client_os)
    if os_family is None:
        raise HTTPException(422, "E_WORKSPACE_PATH")
    root = canonicalize(body.workspace_root, PathContext(os_family))
    if (root.error_code or root.unresolved or not root.is_absolute or root.escaped
            or any(char in root.path for char in "*?[")):
        raise HTTPException(422, "E_WORKSPACE_PATH")
    workspace_id = hashlib.sha256(
        json.dumps([root.identity, body.host], ensure_ascii=False).encode()
    ).hexdigest()
    async with transaction(get_store(), write=True) as db:
        await db.execute(SCHEMA)
        await db.execute(
            """INSERT INTO workspace_registrations
               VALUES(?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET
                 session_id=excluded.session_id, conversation_title=excluded.conversation_title,
                 last_seen=excluded.last_seen""",
            (workspace_id, root.path, os_family, body.host, body.session_id,
             body.conversation_title, time.time()),
        )
        row = await one(db, "SELECT approved_at FROM workspace_registrations WHERE id=?", (workspace_id,))
    if row["approved_at"] is None:
        return {"state": "pending", "workspace_id": workspace_id}
    task_id = f"workspace-{workspace_id}"
    await bind_session(body.session_id, BindBody(
        task_id=task_id, workspace_root=root.path, client_os=os_family, host=body.host,
        conversation_title=body.conversation_title, runtime_id=body.runtime_id,
    ), request.headers.get("x-agentguard-token"))
    return {"state": "ready", "workspace_id": workspace_id, "task_id": task_id}


@router.get("/space/workspaces")
async def list_workspaces(request: Request):
    if request.state.identity["credential_kind"] != "web":
        raise HTTPException(403, "E_AUTH_FORBIDDEN")
    async with transaction(get_store(), write=True) as db:
        await db.execute(SCHEMA)
        async with db.execute("SELECT * FROM workspace_registrations ORDER BY last_seen DESC") as cursor:
            return {"items": [dict(row) async for row in cursor]}


@router.post("/space/workspaces/{workspace_id}/approve")
async def approve_workspace(workspace_id: str, request: Request):
    identity = request.state.identity
    if identity["credential_kind"] != "web":
        raise HTTPException(403, "E_AUTH_FORBIDDEN")
    async with transaction(get_store(), write=True) as db:
        await db.execute(SCHEMA)
        row = await one(db, "SELECT * FROM workspace_registrations WHERE id=?", (workspace_id,))
        if row is None:
            raise HTTPException(404, "E_WORKSPACE_NOT_FOUND")
        task_id = f"workspace-{workspace_id}"
        if row["approved_at"] is None:
            now = time.time()
            root = row["workspace_root"]
            await db.execute(
                "INSERT INTO tasks(task_id,goal,work_dir,created_at,client_os,workspace_root) VALUES(?,?,?,?,?,?)",
                (task_id, row["conversation_title"] or root, root, now, row["client_os"], root),
            )
            await db.execute(
                "INSERT INTO task_permissions(task_id,path,level,updated_by,updated_at) VALUES(?,?,?,?,?)",
                (task_id, root.rstrip("/") + "/**", "read", identity["member_id"], now),
            )
            await db.execute("UPDATE workspace_registrations SET approved_at=? WHERE id=?", (now, workspace_id))
    return {"state": "ready", "task_id": task_id}
