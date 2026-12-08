"""F-011 / F-012 / F-015 / F-016：Hub 协议回归测试。

覆盖：
- 合法 event → event_ack ok；非法帧 → event_ack ok=false 且不抛断连接；
- permit 处理异常 → 仍回 permit_response（deny + fail-closed），不永久挂起；
- 文件 permit 的 block 映射为 deny（缺 operation 等由 L5 产出 block）；
- lease_release 优先按 lease_id 释放并回执；
- lease_request 缺 client_os + 盘符路径 → granted=false + E_PATH_CONTEXT_REQUIRED。
"""
from _sandbox_loop import run

from app.hub import HubManager
from app.lease import LeaseStore
from app.models import AgentSource
from app.pathutil import PathContext


class _FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)


class _Handler:
    def __init__(self, verdict="ok", reason="", raise_exc=False):
        self.verdict = verdict
        self.reason = reason
        self.raise_exc = raise_exc

    async def __call__(self, ev):
        if self.raise_exc:
            raise RuntimeError("handler boom")
        return {"verdict": self.verdict, "reason": self.reason}


def _hub(handler, lease=None):
    return HubManager(
        token="test-token", event_handler=handler,
        lease=lease or LeaseStore(), instruction_store=None)


def test_event_ack_and_invalid_frame():
    run(_event_ack())


async def _event_ack():
    ws = _FakeWS()
    hub = _hub(_Handler("ok"))
    await hub._dispatch("codearts", ws, {
        "type": "event", "event_id": "e1",
        "event": {
            "session_id": "s", "agent": AgentSource.CODEARTS.value,
            "type": "message_added", "timestamp": 1.0,
            "payload": {"message": {"role": "user", "content": "x"}},
        },
    })
    ack = ws.sent[-1]
    assert ack["type"] == "event_ack"
    assert ack["ok"] is True
    assert ack["event_id"] == "e1"
    assert ack["verdict"] == "ok"

    # 非法帧：缺 timestamp/agent/type → 只回失败，不抛出
    await hub._dispatch("codearts", ws, {
        "type": "event", "event_id": "e2",
        "event": {"session_id": "s"},
    })
    bad = ws.sent[-1]
    assert bad["type"] == "event_ack"
    assert bad["ok"] is False
    assert bad["error_code"] == "E_EVENT_INVALID"


def test_permit_exception_still_replies():
    run(_permit_exception())


async def _permit_exception():
    ws = _FakeWS()
    hub = _hub(_Handler(raise_exc=True))
    await hub._dispatch("dsh", ws, {
        "type": "permit_request", "request_id": "r1",
        "session_id": "s", "tool": "pwsh",
    })
    response = ws.sent[-1]
    assert response["type"] == "permit_response"
    assert response["request_id"] == "r1"
    assert response["decision"] == "deny"
    assert "fail-closed" in response["reason"]


def test_permit_block_maps_to_deny():
    run(_permit_block())


async def _permit_block():
    ws = _FakeWS()
    hub = _hub(_Handler("block", "E_OPERATION_REQUIRED"))
    await hub._dispatch("dsh", ws, {
        "type": "permit_request", "request_id": "r2",
        "session_id": "s", "tool": "read_file",
        "path": "C:\\work\\a.txt",
    })
    response = ws.sent[-1]
    assert response["decision"] == "deny"
    assert response["reason"] == "E_OPERATION_REQUIRED"


def test_lease_release_by_id_and_request_context():
    run(_lease())


async def _lease():
    lease = LeaseStore()
    hub = _hub(_Handler("ok"), lease=lease)
    hub.conn_ctx["dsh"] = {"client_os": None, "workspace_root": None}
    ws = _FakeWS()

    granted, _exp, lease_id = lease.acquire_scoped(
        PathContext("windows", "C:\\work"),
        "C:\\work\\a.txt", "s1", "write")
    assert granted is True

    await hub._dispatch("dsh", ws, {
        "type": "lease_release", "lease_id": lease_id, "session_id": "s1",
    })
    release_ack = ws.sent[-1]
    assert release_ack["type"] == "lease_release_ack"
    assert release_ack["released"] is True

    # 缺 client_os + 盘符路径：拒绝并带可预测错误码
    await hub._dispatch("dsh", ws, {
        "type": "lease_request", "path": "C:\\work\\b.txt",
        "session_id": "s2", "mode": "write",
        "request_id": "req-1",
    })
    result = ws.sent[-1]
    assert result["type"] == "lease_result"
    assert result["granted"] is False
    assert result["error_code"] == "E_PATH_CONTEXT_REQUIRED"
    # D-4：请求级 id 必须回显，客户端才能按请求配对
    assert result["request_id"] == "req-1"