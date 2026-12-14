"""Authenticate space credentials before selecting an isolated Hub runtime."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

import aiosqlite
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.datastructures import Headers, QueryParams
from starlette.responses import JSONResponse, RedirectResponse

from .auth import Principal, _same_token, allow_message_body, request_principal
from .config import settings
from .deployment import InstanceBoundary, single_process
from .main import HubRuntime, app as hub_app, current_runtime
from .semantic_alerts import worker
from .workspaces import router as workspace_router
from . import shared_resources
from .lease import LeaseStore, LeasePathError


REGISTRY = """
CREATE TABLE IF NOT EXISTS spaces (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
    manager_approval INTEGER NOT NULL DEFAULT 0,
    manager_rollback INTEGER NOT NULL DEFAULT 0, report_body INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY, space_id TEXT NOT NULL REFERENCES spaces(id),
    name TEXT NOT NULL, manager INTEGER NOT NULL,
    UNIQUE(space_id,name)
);
CREATE TABLE IF NOT EXISTS credentials (
    id TEXT PRIMARY KEY, member_id TEXT NOT NULL REFERENCES members(id),
    digest TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS trials (
    space_id TEXT PRIMARY KEY REFERENCES spaces(id), source TEXT NOT NULL,
    issued REAL NOT NULL, expires REAL, revoked REAL
);
"""


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SpaceBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["private", "organization"]
    manager_name: str = Field(min_length=1, max_length=100)


class MemberBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class GroupPolicy(BaseModel):
    manager_approval: bool
    manager_rollback: bool
    report_body: bool


class SpaceRegistry:
    def __init__(self, directory: Path):
        self.directory = directory
        self.database = directory / "registry.sqlite"
        self.runtimes = {}
        self.runtime_lock = asyncio.Lock()
        self.classifiers = {}
        self.connections = {}
        self.resource_leases = {}

    @asynccontextmanager
    async def connect(self):
        async with aiosqlite.connect(self.database) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys=ON")
            yield db

    async def initialize(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        async with self.connect() as db:
            await db.executescript(REGISTRY)
            await db.executescript(shared_resources.SCHEMA)

    async def close(self):
        for task in self.classifiers.values():
            task.cancel()
        for task in self.classifiers.values():
            with suppress(asyncio.CancelledError):
                await task

    async def credential(self, token):
        if not token or len(token) > 512:
            return None
        async with self.connect() as db:
            async with db.execute(
                """SELECT c.id AS credential_id,c.kind AS credential_kind,
                          m.id AS member_id,m.name AS member_name,m.manager,s.*,t.issued,t.expires
                   FROM credentials c JOIN members m ON c.member_id=m.id
                   JOIN spaces s ON s.id=m.space_id
                   LEFT JOIN trials t ON t.space_id=s.id
                   WHERE c.digest=? AND c.revoked_at IS NULL AND t.revoked IS NULL""",
                (fingerprint(token),),
            ) as cursor:
                row = await cursor.fetchone()
            if row and row["issued"] is not None:
                if row["expires"] is None:
                    await db.execute("UPDATE trials SET expires=? WHERE space_id=? AND expires IS NULL AND revoked IS NULL",
                                     (time.time()+48*3600,row["id"]))
                    await db.commit()
                    return await self.credential(token)
                if row["expires"] <= time.time():
                    return None
        return dict(row) if row else None

    async def member(self, space_id, member_id):
        async with self.connect() as db:
            async with db.execute(
                "SELECT id,name,manager FROM members WHERE space_id=? AND id=?",
                (space_id, member_id),
            ) as cursor:
                row = await cursor.fetchone()
        return dict(row) if row else None

    async def members(self, space_id):
        async with self.connect() as db:
            async with db.execute(
                """SELECT m.id,m.name,m.manager,c.id AS credential_id,c.kind,c.revoked_at
                   FROM members m LEFT JOIN credentials c ON c.member_id=m.id
                   WHERE m.space_id=? ORDER BY m.name,c.kind""",
                (space_id,),
            ) as cursor:
                rows = await cursor.fetchall()
        members = {}
        for row in rows:
            member = members.setdefault(row["id"], {key: row[key] for key in ("id", "name", "manager")})
            member.setdefault("credentials", []).append({key: row[key] for key in (
                "credential_id", "kind", "revoked_at")})
        return list(members.values())

    async def issue_member(self, db, space_id, name, manager):
        member_id = uuid.uuid4().hex
        await db.execute("INSERT INTO members VALUES(?,?,?,?)", (member_id, space_id, name, manager))
        tokens = {}
        for kind in ("web", "exec"):
            token = secrets.token_urlsafe(32)
            await db.execute("INSERT INTO credentials VALUES(?,?,?,?,NULL)",
                             (uuid.uuid4().hex, member_id, fingerprint(token), kind))
            tokens[kind] = token
        return {"member_id": member_id, "name": name, "tokens": tokens}

    async def runtime(self, member_id, space_id):
        async with self.runtime_lock:
            if member_id not in self.runtimes:
                # This identifier comes from the registry's generated member IDs.
                runtime = HubRuntime(str(self.directory / f"member-{member_id}.sqlite"))
                runtime.hub.lease = self.resource_leases.setdefault(space_id, LeaseStore())
                async def resolve_resource(evidence, path, ctx, message):
                    if message["type"] == "lease_request":
                        session_id = message.get("session_id", "")
                        binding = await runtime.store.get_binding(session_id)
                        if not binding or binding.get("principal") != member_id:
                            raise LeasePathError("E_SESSION_SCOPE")
                        decision = await runtime.permission_service.check(
                            message.get("mode", "write"), path, session_id, request_ctx=ctx,
                            strict=True, legacy_fallback=False, unbound_policy="deny", permit_request=True)
                        if decision.decision == "deny":
                            raise LeasePathError(decision.error_code or "E_RESOURCE_PERMISSION")
                    return await shared_resources.resolve(self, space_id, member_id, evidence, path, ctx)
                runtime.hub.resource_resolver = resolve_resource
                await runtime.initialize()
                self.runtimes[member_id] = runtime
                if settings.semantic_alerts_enabled:
                    self.classifiers[member_id] = asyncio.create_task(worker(runtime.store))
            return self.runtimes[member_id]

    async def revoke(self, space_id, credential_id, actor_id):
        async with self.connect() as db:
            result = await db.execute(
                """UPDATE credentials SET revoked_at=?
                   WHERE id=? AND revoked_at IS NULL AND member_id IN (
                     SELECT id FROM members WHERE space_id=? AND (id<>? OR credentials.kind='exec')
                   )""",
                (time.time(), credential_id, space_id, actor_id),
            )
            await db.commit()
        if result.rowcount != 1:
            raise HTTPException(404, "E_SPACE_CREDENTIAL")
        for close in list(self.connections.get(credential_id, ())):
            await close()


def public_identity(identity):
    return {"space_id": identity["id"], "space_name": identity["name"],
            "space_kind": identity["kind"], "member_id": identity["member_id"],
            "member_name": identity["member_name"], "is_manager": bool(identity["manager"]),
            "credential_kind": identity["credential_kind"],
            "can_approve": bool(identity["manager"] or not identity["manager_approval"]),
            "can_rollback": bool(identity["manager"] or not identity["manager_rollback"]),
            "report_body": identity["kind"] == "private" or bool(identity["report_body"])}


class SpaceIngress:
    def __init__(self, app, registry):
        self.app = app
        self.registry = registry

    async def __call__(self, scope, receive, send):
        transport = scope["type"]
        if transport not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        web = transport == "http"
        if web and path == "/" and scope["method"] in ("GET", "HEAD"):
            await RedirectResponse("/ui/#/home", status_code=302)(scope, receive, send)
            return
        if web and (path in ("/health", "/ui", "/ui/", "/space/bootstrap", "/ui/mark.svg", "/ui/clients.zip", "/ui/console.png", "/ui/sidebar.png", "/trial", "/trial/revoke", "/trial/list",
                             "/ui/team.mp4", "/ui/review.mp4", "/ui/verify.mp4")
                    or re.fullmatch(r"/ui/[a-z_]+\.(?:html|js|css)", path)):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        token = (headers.get("x-agentguard-token") if web else
                 QueryParams(scope["query_string"].decode()).get("token"))
        identity = await self.registry.credential(token)
        if identity is None:
            await self.reject(web, scope, receive, send, 401, "E_SPACE_CREDENTIAL")
            return
        management = identity["credential_kind"] == "web"
        member_id = identity["member_id"]
        delegated = headers.get("x-agentguard-member") if web else None
        if delegated and delegated != member_id:
            if (not management or not identity["manager"] or identity["kind"] != "organization"
                    or not await self.registry.member(identity["id"], delegated)):
                await self.reject(web, scope, receive, send, 403, "E_SPACE_MEMBER")
                return
            member_id = delegated
            if not identity["report_body"] and not self.audit_metadata_route(path):
                await self.reject(web, scope, receive, send, 403, "E_SPACE_BODY_DISABLED")
                return

        if not web and (management or path != "/ws/agent"):
            await self.reject(web, scope, receive, send, 403, "E_AUTH_FORBIDDEN")
            return
        mutation = web and scope["method"] not in ("GET", "HEAD", "OPTIONS")
        if (mutation and not management and path.startswith('/sessions/')
                and path.endswith(('/rollback', '/rollback-confirmation'))):
            await self.reject(web, scope, receive, send, 403, 'E_AUTH_FORBIDDEN')
            return
        if mutation and (path.endswith("/bind") or management and path == "/events"):
            await self.reject(web, scope, receive, send, 403, "E_AUTH_FORBIDDEN")
            return
        if mutation and management and not identity["manager"]:
            if not self.member_action(path, identity):
                await self.reject(web, scope, receive, send, 403, "E_SPACE_MANAGER_REQUIRED")
                return
        if (mutation and not management and path.startswith("/space/")
                and path != "/space/workspaces/register"):
            await self.reject(web, scope, receive, send, 403, "E_AUTH_FORBIDDEN")
            return

        scope.setdefault("state", {}).update(identity=identity, data_member_id=member_id)
        roles = frozenset(("admin", "reader")) if management else frozenset(("exec",))
        auth_context = request_principal.set((token, Principal(identity["member_id"], roles, "spaces")))
        body_context = allow_message_body.set(identity["kind"] == "private" or bool(identity["report_body"]))
        runtime_context = None
        try:
            runtime_context = current_runtime.set(await self.registry.runtime(member_id, identity["id"]))
            if web:
                await self.app(scope, receive, send)
            else:
                await self.websocket(scope, receive, send, token, identity["credential_id"], identity["expires"])
        finally:
            if runtime_context is not None:
                current_runtime.reset(runtime_context)
            allow_message_body.reset(body_context)
            request_principal.reset(auth_context)

    @staticmethod
    def member_action(path, identity):
        if path == "/collaboration" or path.startswith("/collaboration/"):
            return True
        if path == "/ui/audit-context" or path.startswith("/space/workspaces/") and path.endswith("/approve"):
            return True
        if path.endswith("/decide") and path.startswith("/approvals/"):
            return not identity["manager_approval"]
        if path.startswith("/sessions/") and path.endswith(("/rollback", "/rollback-confirmation")):
            return not identity["manager_rollback"]
        return path.startswith("/alerts/") and path.endswith("/disposition")

    @staticmethod
    def audit_metadata_route(path):
        if path == "/space" or path.startswith("/space/") or path in ("/ui/auth", "/ui/audit-context"):
            return True
        if any(path == prefix or path.startswith(prefix + "/")
               for prefix in ("/operations", "/approvals", "/alerts", "/review-presets")):
            return True
        return path.startswith("/sessions/") and path.endswith(
            ("/rollback", "/rollback-candidates", "/rollback-confirmation", "/rollbacks"))

    @staticmethod
    async def reject(web, scope, receive, send, status, code):
        if web:
            await JSONResponse({"detail": code}, status_code=status)(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})

    async def websocket(self, scope, receive, send, token, credential_id, expires=None):
        connections = self.registry.connections.setdefault(credential_id, set())
        revoked = asyncio.Event()

        async def close():
            revoked.set()

        async def receive_live():
            read = asyncio.create_task(receive())
            stop = asyncio.create_task(revoked.wait())
            try:
                await asyncio.wait((read, stop), return_when=asyncio.FIRST_COMPLETED)
                identity = None if revoked.is_set() else await self.registry.credential(token)
                if identity is None:
                    await send({"type": "websocket.close", "code": 4401})
                    return {"type": "websocket.disconnect", "code": 4401}
                allow_message_body.set(identity["kind"] == "private" or bool(identity["report_body"]))
                return read.result()
            finally:
                for task in (read, stop):
                    if not task.done():
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task

        async def send_live(message):
            if revoked.is_set():
                raise OSError("AgentGuard credential revoked")
            await send(message)

        connections.add(close)
        deadline = asyncio.get_running_loop().call_later(max(0, expires-time.time()), revoked.set) if expires else None
        try:
            await self.app(scope, receive_live, send_live)
        finally:
            if deadline:
                deadline.cancel()
            connections.discard(close)
            if not connections:
                self.registry.connections.pop(credential_id, None)


def create_app(directory: Path, bootstrap_token: str):
    registry = SpaceRegistry(directory)

    @asynccontextmanager
    async def lifespan(_app):
        with single_process(registry.database):
            await registry.initialize()
            try:
                yield
            finally:
                await registry.close()

    app = FastAPI(title="AgentGuard Spaces", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SpaceIngress, registry=registry)
    app.add_middleware(InstanceBoundary)

    def trial_limit():
        try:
            return max(0, min(20, int(os.getenv("AGENTGUARD_TRIAL_LIMIT", "0"))))
        except ValueError:
            return 0

    @app.get("/trial")
    async def trial_status():
        async with registry.connect() as db:
            async with db.execute("SELECT COUNT(*) FROM trials") as cur:
                return {"remaining": max(0, trial_limit() - (await cur.fetchone())[0])}

    @app.post("/trial")
    async def trial_issue(request: Request):
        if request.headers.get("x-trial-request") != "create" or not trial_limit():
            raise HTTPException(403, "E_TRIAL_DISABLED")
        now = time.time()
        sid = uuid.uuid4().hex
        source = fingerprint(request.client.host if request.client else "unknown")
        async with registry.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute("SELECT count(*),max(CASE WHEN source=? THEN issued END) FROM trials",(source,)) as cur:
                count,last = await cur.fetchone()
            if count >= trial_limit() or (last and now-last < 60):
                raise HTTPException(429,"E_TRIAL_LIMIT")
            name = f"体验空间 {count+1:02d}"
            await db.execute("INSERT INTO spaces(id,name,kind) VALUES(?,?,'private')",(sid,name))
            credentials = await registry.issue_member(db,sid,"体验用户",True)
            await db.execute("INSERT INTO trials VALUES(?,?,?,NULL,NULL)",(sid,source,now))
            await db.commit()
        return JSONResponse({"space":name,"id":sid,"tokens":credentials["tokens"]},headers={"Cache-Control":"no-store"})

    @app.get("/trial/list")
    async def trial_list(request: Request):
        if len(bootstrap_token)<32 or not _same_token(request.headers.get("x-agentguard-token",""),bootstrap_token):
            raise HTTPException(403,"E_SPACE_CREDENTIAL")
        async with registry.connect() as db:
            rows = await db.execute_fetchall(
                "SELECT s.id,s.name,t.issued,t.expires,t.revoked FROM trials t "
                "JOIN spaces s ON s.id=t.space_id ORDER BY t.issued")
        return JSONResponse([dict(zip(("id","name","issued","expires","revoked"), row))
                             for row in rows], headers={"Cache-Control":"no-store"})

    @app.post("/trial/revoke")
    async def trial_revoke(request: Request):
        if len(bootstrap_token)<32 or not _same_token(request.headers.get("x-agentguard-token",""),bootstrap_token):
            raise HTTPException(403,"E_SPACE_CREDENTIAL")
        sid = request.headers.get("x-trial-space","")
        async with registry.connect() as db:
            updated = await db.execute("UPDATE trials SET revoked=? WHERE space_id=?", (time.time(),sid))
            if not updated.rowcount:
                raise HTTPException(404,"E_TRIAL_MISSING")
            ids = await db.execute_fetchall("SELECT c.id FROM credentials c JOIN members m ON m.id=c.member_id WHERE m.space_id=?", (sid,))
            await db.commit()
        for item in ids:
            for close in list(registry.connections.get(item[0],())):
                await close()
        return {"revoked":True}

    @app.post("/space/bootstrap", status_code=201)
    async def bootstrap(body: SpaceBody, request: Request):
        if len(bootstrap_token) < 32 or not _same_token(
                request.headers.get("x-agentguard-token", ""), bootstrap_token):
            raise HTTPException(401, "E_SPACE_CREDENTIAL")
        space_id = uuid.uuid4().hex
        async with registry.connect() as db:
            await db.execute("INSERT INTO spaces(id,name,kind) VALUES(?,?,?)",
                             (space_id, body.name, body.kind))
            result = await registry.issue_member(db, space_id, body.manager_name, True)
            await db.commit()
        return {"space_id": space_id, **result}

    @app.get("/space")
    async def identity(request: Request):
        return {**public_identity(request.state.identity), "data_member_id": request.state.data_member_id}

    def group_manager(request):
        identity = request.state.identity
        if (identity["credential_kind"] != "web" or not identity["manager"]
                or identity["kind"] != "organization"):
            raise HTTPException(403, "E_SPACE_MANAGER_REQUIRED")
        return identity

    @app.get("/space/members")
    async def members(request: Request):
        return {"items": await registry.members(group_manager(request)["id"])}

    @app.post("/space/members", status_code=201)
    async def add_member(body: MemberBody, request: Request):
        identity = group_manager(request)
        try:
            async with registry.connect() as db:
                member = await registry.issue_member(db, identity["id"], body.name, False)
                await db.commit()
        except aiosqlite.IntegrityError as exc:
            raise HTTPException(409, "E_SPACE_MEMBER_EXISTS") from exc
        return member

    @app.delete("/space/credentials/{credential_id}")
    async def revoke(credential_id: str, request: Request):
        identity = group_manager(request)
        await registry.revoke(identity["id"], credential_id, identity["member_id"])
        return {"ok": True}

    @app.get("/space/policy")
    async def get_policy(request: Request):
        identity = group_manager(request)
        return {key: bool(identity[key]) for key in ("manager_approval", "manager_rollback", "report_body")}

    @app.put("/space/policy")
    async def set_policy(body: GroupPolicy, request: Request):
        identity = group_manager(request)
        async with registry.connect() as db:
            await db.execute("UPDATE spaces SET manager_approval=?,manager_rollback=?,report_body=? WHERE id=?",
                             (body.manager_approval, body.manager_rollback, body.report_body, identity["id"]))
            await db.commit()
            if body.report_body != bool(identity["report_body"]):
                async with db.execute(
                    """SELECT c.id FROM credentials c JOIN members m ON c.member_id=m.id
                       WHERE m.space_id=? AND c.kind='exec' AND c.revoked_at IS NULL""",
                    (identity["id"],),
                ) as cursor:
                    keys = [row["id"] async for row in cursor]
                for key in keys:
                    for close in list(registry.connections.get(key, ())):
                        await close()
        return body

    app.include_router(workspace_router)
    app.include_router(shared_resources.router(registry))
    app.mount("/", hub_app)
    return app


app = create_app(Path(os.getenv("AGENTGUARD_SPACES_DIR", "data/spaces")),
                 os.getenv("AGENTGUARD_BOOTSTRAP_TOKEN", ""))
