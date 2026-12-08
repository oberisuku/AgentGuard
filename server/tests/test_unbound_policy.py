"""F-005 / D-8：未绑定会话策略测试。

覆盖：
- check 层 deny / observe / allow 三值；
- 不传策略时保持 legacy allow（守护既有基线）；
- L5 真实事件通道注入 settings.unbound_policy（默认 deny）；
- observe 在 L5 映射为 SUSPICIOUS（只记录、不阻断）。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, Event, EventType, Verdict
from app.permission import Decision, PermissionService
from app.rules.engine import SessionContext
from app.rules.l5_task_permission import L5TaskPermission


def test_check_unbound_policies(tmp_path):
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    svc = PermissionService(store)

    denied = await svc.check(
        "write", "/repo/a.py", "s-none", unbound_policy="deny")
    assert denied.decision == "deny"
    assert denied.error_code == "E_UNBOUND_SESSION"

    observed = await svc.check(
        "write", "/repo/a.py", "s-none", unbound_policy="observe")
    assert observed.decision == "allow"
    assert observed.observed is True

    allowed = await svc.check(
        "write", "/repo/a.py", "s-none", unbound_policy="allow")
    assert allowed.decision == "allow"
    assert allowed.observed is False

    # 直接调用不传策略：保持 legacy allow（守护既有 test_check_deny_and_unbound）
    legacy = await svc.check("write", "/repo/a.py", "s-none")
    assert legacy.decision == "allow"
    assert legacy.observed is False


class _Recorder:
    def __init__(self, decision):
        self.decision = decision
        self.seen = {}

    async def check(self, operation, path, session_id, **kwargs):
        self.seen = kwargs
        return self.decision


def _strict_file_event():
    return Event(
        session_id="s", agent=AgentSource.DSH,
        type=EventType.TOOL_PRE_EXECUTE, timestamp=1.0,
        payload={"tool": "read_file", "path": "/repo/a.py",
                 "operation": "read", "strict_context": True},
    )


def test_l5_injects_configured_policy_deny():
    async def _go():
        recorder = _Recorder(Decision(
            "deny", "未绑定任务（策略拒绝）", error_code="E_UNBOUND_SESSION"))
        result = await L5TaskPermission(recorder)(
            _strict_file_event(), SessionContext(session_id="s"))
        assert result.verdict == Verdict.BLOCK
        assert recorder.seen["unbound_policy"] == settings.unbound_policy

    run(_go())


def test_l5_observe_maps_suspicious():
    async def _go():
        recorder = _Recorder(Decision(
            "allow", "未绑定任务（仅观测，不阻断）", observed=True))
        result = await L5TaskPermission(recorder)(
            _strict_file_event(), SessionContext(session_id="s"))
        assert result.verdict == Verdict.SUSPICIOUS

    run(_go())