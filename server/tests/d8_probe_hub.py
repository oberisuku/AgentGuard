"""Isolated D8 fixture. Run with Uvicorn and a dedicated random test token."""
import asyncio
import hashlib
import os
from hmac import compare_digest
from pathlib import PurePosixPath, PureWindowsPath

from fastapi import FastAPI, Header, HTTPException

from app.hub import HubManager
from app.lease import LeaseStore

TOKEN = os.environ["AGENTGUARD_D8_TOKEN"]
if len(TOKEN) < 32:
    raise ValueError("AGENTGUARD_D8_TOKEN must be a dedicated random token")

CURRENT = "AgentGuard D8 current\n"
RESTORE = "AgentGuard D8 original\n"
FILE_NAME = "agentguard-d8.txt"
OPERATION_ID = "d8-mismatched-digest"


def digest(value):
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()


async def ignore_event(_event):
    return {"verdict": "ok"}


class ProbeHub(HubManager):
    host_ack = None
    transmitted = None

    async def _send_instruction(self, ws, action, scope, args, instruction_id=None):
        # Change only the content, after the normal rollback dispatcher chose the original digest.
        args = {**args, "content": RESTORE + "intentionally mismatched test content\n"}
        self.transmitted = {
            "declared_digest": args["content_digest"],
            "actual_digest": digest(args["content"]),
            "instruction_id": instruction_id,
        }
        return await super()._send_instruction(ws, action, scope, args, instruction_id)

    async def _dispatch(self, agent, ws, msg, **context):
        instruction_id = msg.get("instruction_id")
        if (msg.get("type") == "instruction_ack" and isinstance(instruction_id, str)
                and msg.get("operation_id") == OPERATION_ID):
            waiter = self.rollback_waiters.get(instruction_id)
            if waiter and waiter[0] is ws and not waiter[1].done():
                self.host_ack = {key: msg.get(key) for key in
                                 ("instruction_id", "operation_id", "ok", "result", "error_code")}
        return await super()._dispatch(agent, ws, msg, **context)


hub = ProbeHub(token=TOKEN, event_handler=ignore_event, lease=LeaseStore())
lock = asyncio.Lock()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_api_websocket_route("/ws/agent", hub.handle)


def authenticate(token):
    if not token or not compare_digest(token.encode(), TOKEN.encode()):
        raise HTTPException(401, "D8 test credential required")


@app.get("/health")
async def health(x_agentguard_token: str | None = Header(None)):
    authenticate(x_agentguard_token)
    return {"fixture": "agentguard-d8"}


@app.get("/ready")
async def ready(x_agentguard_token: str | None = Header(None)):
    authenticate(x_agentguard_token)
    return {"ready": hub.is_connected("codearts") and hub.capabilities("codearts").get("rollback") is True}


@app.post("/probe")
async def probe(x_agentguard_token: str | None = Header(None)):
    authenticate(x_agentguard_token)
    async with lock:
        ws = hub.conns.get("codearts")
        context = hub.conn_ctx.get("codearts") or {}
        root = context.get("workspace_root")
        path_type = PureWindowsPath if context.get("client_os") == "windows" else PurePosixPath
        if not ws or not isinstance(root, str) or not path_type(root).is_absolute():
            raise HTTPException(409, "D8 test hook not connected")
        hub.host_ack = hub.transmitted = None
        result = await hub.restore_snapshot("codearts", hub.connection_ids[ws], {
            "operation_id": OPERATION_ID, "session_id": "d8-test", "mode": "file_chain",
            "path": str(path_type(root) / FILE_NAME), "content": RESTORE,
            "content_digest": digest(RESTORE), "expect_current_digest": digest(CURRENT),
            "triggered_by": "d8-isolated-test",
        })
        return {"hub": result, "host_ack": hub.host_ack, "transmitted": hub.transmitted}
