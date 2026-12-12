"""Space-owned storage mappings. Client observations require explicit manager approval."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .lease import LeasePathError
from .pathutil import canonicalize, is_within

SCHEMA = """
CREATE TABLE IF NOT EXISTS shared_stores (
 id TEXT PRIMARY KEY, space_id TEXT NOT NULL, name TEXT NOT NULL,
 case_sensitive INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS storage_mounts (
 id TEXT PRIMARY KEY, space_id TEXT NOT NULL, member_id TEXT NOT NULL,
 device_id TEXT NOT NULL, host TEXT NOT NULL, local_root TEXT NOT NULL,
 source TEXT NOT NULL, kind TEXT NOT NULL, share_id TEXT,
 prefix TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'pending',
 observed_at REAL NOT NULL, decided_by TEXT, decided_at REAL
);
CREATE TABLE IF NOT EXISTS resource_management_audit (
 id INTEGER PRIMARY KEY, space_id TEXT NOT NULL, actor TEXT NOT NULL,
 action TEXT NOT NULL, target TEXT NOT NULL, at REAL NOT NULL
);
"""


class StoreBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    case_sensitive: bool = True


class MappingBody(BaseModel):
    share_id: str
    prefix: str = Field(default="", max_length=1024)


def manager(request):
    identity = request.state.identity
    if identity["credential_kind"] != "web" or not identity["manager"]:
        raise HTTPException(403, "E_SPACE_MANAGER_REQUIRED")
    return identity


async def audit(db, identity, action, target):
    await db.execute("INSERT INTO resource_management_audit(space_id,actor,action,target,at) VALUES(?,?,?,?,?)",
                     (identity["id"], identity["member_id"], action, target, time.time()))


def router(registry):
    api = APIRouter()

    @api.get("/space/resources")
    async def resources(request: Request):
        identity = manager(request)
        async with registry.connect() as db:
            async with db.execute("SELECT * FROM shared_stores WHERE space_id=?", (identity["id"],)) as cur:
                stores = [dict(row) async for row in cur]
            async with db.execute("SELECT * FROM storage_mounts WHERE space_id=? ORDER BY observed_at DESC",
                                  (identity["id"],)) as cur:
                mounts = [dict(row) async for row in cur]
        return {"stores": stores, "mounts": mounts}

    @api.post("/space/resources")
    async def create(body: StoreBody, request: Request):
        identity = manager(request)
        resource_id = uuid.uuid4().hex
        async with registry.connect() as db:
            await db.execute("INSERT INTO shared_stores VALUES(?,?,?,?,0)",
                             (resource_id, identity["id"], body.name, body.case_sensitive))
            await audit(db, identity, "store_create", resource_id)
            await db.commit()
        return {"id": resource_id}

    @api.post("/space/resources/mounts/{mount_id}/approve")
    async def approve(mount_id: str, body: MappingBody, request: Request):
        identity = manager(request)
        prefix = body.prefix.strip("/")
        if ("\\" in prefix or any(p in (".", "..", "") for p in prefix.split("/")) and prefix
                or re.search(r"[\x00-\x1f]", prefix)):
            raise HTTPException(422, "E_RESOURCE_PREFIX")
        async with registry.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute("SELECT * FROM storage_mounts WHERE id=? AND space_id=?",
                                  (mount_id, identity["id"])) as cur:
                previous = await cur.fetchone()
            if previous is None:
                raise HTTPException(404, "E_RESOURCE_NOT_FOUND")
            if previous['state'] not in ('pending', 'revoked'):
                raise HTTPException(409, "E_RESOURCE_MAPPING_STATE")
            if previous['share_id'] and (previous['share_id'] != body.share_id or previous['prefix'] != prefix):
                raise HTTPException(409, "E_RESOURCE_MAPPING_STATE")
            async with db.execute("SELECT id FROM shared_stores WHERE id=? AND space_id=? AND revoked=0",
                                  (body.share_id, identity["id"])) as cur:
                if not await cur.fetchone():
                    raise HTTPException(404, "E_RESOURCE_NOT_FOUND")
            result = await db.execute(
                "UPDATE storage_mounts SET share_id=?,prefix=?,state='approved',decided_by=?,decided_at=? "
                "WHERE id=? AND space_id=? AND state IN ('pending','revoked')",
                (body.share_id, prefix, identity["member_id"], time.time(), mount_id, identity["id"]))
            if result.rowcount != 1:
                raise HTTPException(409, "E_RESOURCE_MAPPING_STATE")
            await audit(db, identity, "mount_approve", mount_id)
            await db.commit()
        return {"ok": True}

    @api.delete("/space/resources/mounts/{mount_id}")
    async def revoke_mount(mount_id: str, request: Request):
        identity = manager(request)
        async with registry.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            result = await db.execute("UPDATE storage_mounts SET state='revoked' WHERE id=? AND space_id=?",
                                      (mount_id, identity["id"]))
            if result.rowcount != 1:
                raise HTTPException(404, "E_RESOURCE_NOT_FOUND")
            await audit(db, identity, "mount_revoke", mount_id)
            await db.commit()
        return {"ok": True}

    return api


async def resolve(registry, space_id, member_id, evidence, path, ctx):
    """Resolve only the requesting member's observed mapping; never accept a client share ID."""
    if not isinstance(evidence, dict):
        raise LeasePathError("E_RESOURCE_CLIENT_UPGRADE")
    device = evidence.get("device_key", "")
    if not isinstance(device, str) or not re.fullmatch(r"[0-9a-f]{64}", device):
        raise LeasePathError("E_RESOURCE_DEVICE")
    device_id = hashlib.sha256(device.encode()).hexdigest()
    target = canonicalize(path, ctx)
    actual = canonicalize(evidence.get("resolved_path", ""), ctx)
    if target.error_code or actual.error_code or not actual.is_absolute:
        raise LeasePathError("E_RESOURCE_PATH")
    # Aliases must be resolved before the request so permissions and leases name the same target.
    if target.identity != actual.identity:
        raise LeasePathError("E_RESOURCE_PATH_CHANGED")
    mount = evidence.get("mount")
    if mount is None:
        async with registry.connect() as db:
            async with db.execute("SELECT local_root FROM storage_mounts WHERE space_id=? AND member_id=? AND device_id=?",
                                  (space_id, member_id, device_id)) as cur:
                roots = await cur.fetchall()
        if any(is_within(actual.identity, canonicalize(row['local_root'], ctx).identity) for row in roots):
            raise LeasePathError('E_RESOURCE_MOUNT_REQUIRED')
        key = json.dumps(["local", space_id, device_id, actual.identity])
        return key
    if not isinstance(mount, dict) or mount.get("kind") not in ("smb", "nfs"):
        raise LeasePathError("E_RESOURCE_MOUNT_UNSUPPORTED")
    root = canonicalize(mount.get("root", ""), ctx)
    source = mount.get("source")
    if (root.error_code or not root.is_absolute or not is_within(actual.identity, root.identity)
            or not isinstance(source, str) or not source or len(source) > 2048):
        raise LeasePathError("E_RESOURCE_MOUNT")
    kind = mount["kind"]
    key_parts = [space_id, member_id, device_id, root.identity, source, kind]
    mapping_id = hashlib.sha256(json.dumps(key_parts).encode()).hexdigest()
    async with registry.connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT INTO storage_mounts(id,space_id,member_id,device_id,host,local_root,source,kind,observed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET observed_at=excluded.observed_at",
            (mapping_id, space_id, member_id, device_id, str(ctx.host or "")[:250], root.path,
             source, kind, time.time()))
        async with db.execute(
            "SELECT m.*,s.case_sensitive,s.revoked FROM storage_mounts m LEFT JOIN shared_stores s ON s.id=m.share_id "
            "WHERE m.id=?", (mapping_id,)) as cur:
            row = await cur.fetchone()
        await db.commit()
    if row["state"] != "approved" or row["revoked"]:
        raise LeasePathError("E_RESOURCE_MAPPING_PENDING" if row["state"] == "pending" else "E_RESOURCE_MAPPING_REVOKED")
    relative = actual.path[len(root.path.rstrip("/")):].lstrip("/")
    resource_path = "/".join(p for p in (row["prefix"], relative) if p)
    if not row["case_sensitive"]:
        resource_path = resource_path.casefold()
    return json.dumps(["shared", space_id, row["share_id"], resource_path], ensure_ascii=False)
