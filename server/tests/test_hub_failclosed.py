"""缺陷 2：服务端许可裁决异常 fail-closed 回归测试。

覆盖：permit_request 分支内部异常时 decision 必须为 deny（fail-closed）而非 allow
（fail-open），且仍回送 permit_response 不挂起插件；正常裁决 allow 行为不变。
"""
from _sandbox_loop import run

from app.hub import HubManager
from app.lease import LeaseStore


class FakeWS:
    """记录 send_json 的最小 WebSocket 桩。"""

    def __init__(self):
        self.sent = []

    async def send_json(self, obj):
        self.sent.append(obj)


def _make_hub(event_handler):
    return HubManager(token="t", event_handler=event_handler, lease=LeaseStore())


async def _raise_handler(ev):
    raise RuntimeError("boom")


async def _ok_handler(ev):
    return {"verdict": "ok", "reason": ""}


def _permit_msg(request_id):
    return {
        "type": "permit_request",
        "request_id": request_id,
        "session_id": "s1",
        "tool": "write",
        "path": "/repo/a.py",
        "operation": "write",
    }


def test_permit_exception_fail_closed():
    async def _go():
        ws = FakeWS()
        hub = _make_hub(_raise_handler)
        await hub._dispatch("codearts", ws, _permit_msg("r1"))
        assert ws.sent[-1]["type"] == "permit_response"
        assert ws.sent[-1]["decision"] == "deny"
        assert "fail-closed" in ws.sent[-1]["reason"]
    run(_go())


def test_permit_exception_still_responds():
    async def _go():
        ws = FakeWS()
        hub = _make_hub(_raise_handler)
        await hub._dispatch("codearts", ws, _permit_msg("r2"))
        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "permit_response"
        assert ws.sent[0]["request_id"] == "r2"
    run(_go())


def test_permit_normal_allow_unchanged():
    async def _go():
        ws = FakeWS()
        hub = _make_hub(_ok_handler)
        await hub._dispatch("codearts", ws, _permit_msg("r3"))
        assert ws.sent[-1]["type"] == "permit_response"
        assert ws.sent[-1]["decision"] == "allow"
    run(_go())