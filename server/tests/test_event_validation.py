"""F-015 / F-016：事件校验与 operation 枚举测试。

覆盖：
- 时间戳倒退不再提前返回：仍继续校验 role，非法 role 仍 BLOCK；
- 时间戳倒退的正常消息记为 SUSPICIOUS；
- 新协议（strict_context）文件工具缺 operation → BLOCK E_OPERATION_REQUIRED；
- 非法 operation → BLOCK E_OPERATION_INVALID；
- 命令工具带 path 仍跳过 L5；
- 旧通道缺 operation 保留默认 write（基线兼容）。
"""
from _sandbox_loop import run

from app.models import AgentSource, Event, EventType, Verdict
from app.permission import Decision
from app.rules.engine import LayerResult, SessionContext
from app.rules.l1_structure import L1Structure
from app.rules.l5_task_permission import L5TaskPermission


class _AllowPerm:
    async def check(self, operation, path, session_id, **kwargs):
        return Decision("allow", "fake allow")


def _event(payload, type_=EventType.TOOL_PRE_EXECUTE):
    return Event(session_id="s", agent=AgentSource.DSH, type=type_,
                 timestamp=1.0, payload=payload)


def test_l1_timestamp_rewind_still_validates_role():
    async def _go():
        ctx = SessionContext(session_id="s", last_timestamp=5.0)
        ev = Event(
            session_id="s", agent=AgentSource.DSH,
            type=EventType.MESSAGE_ADDED, timestamp=1.0,
            payload={"message": {"role": "hacker", "content": "x"}},
        )
        result = await L1Structure()(ev, ctx)
        assert result.verdict == Verdict.BLOCK
    run(_go())


def test_l1_timestamp_rewind_normal_message_is_suspicious():
    async def _go():
        ctx = SessionContext(session_id="s", last_timestamp=5.0)
        ev = Event(
            session_id="s", agent=AgentSource.DSH,
            type=EventType.MESSAGE_ADDED, timestamp=1.0,
            payload={"message": {"role": "user", "content": "hello"}},
        )
        result = await L1Structure()(ev, ctx)
        assert result.verdict == Verdict.SUSPICIOUS
    run(_go())


def test_l5_operation_required_in_strict_context():
    async def _go():
        l5 = L5TaskPermission(_AllowPerm())
        ev = _event({
            "tool": "read_file", "path": "C:\\work\\a.txt",
            "strict_context": True,
        })
        result = await l5(ev, SessionContext(session_id="s"))
        assert result.verdict == Verdict.BLOCK
        assert "E_OPERATION_REQUIRED" in result.reason
    run(_go())


def test_l5_invalid_operation_rejected():
    async def _go():
        l5 = L5TaskPermission(_AllowPerm())
        ev = _event({
            "tool": "read_file", "path": "C:\\work\\a.txt",
            "operation": "delete", "strict_context": True,
        })
        result = await l5(ev, SessionContext(session_id="s"))
        assert result.verdict == Verdict.BLOCK
        assert "E_OPERATION_INVALID" in result.reason
    run(_go())


def test_l5_command_tool_with_path_skips():
    async def _go():
        calls = []

        class _Recorder:
            async def check(self, operation, path, session_id, **kwargs):
                calls.append(operation)
                return Decision("deny", "x")

        l5 = L5TaskPermission(_Recorder())
        ev = _event({
            "tool": "bash", "path": "C:\\work\\a.txt",
            "operation": "write", "strict_context": True,
        })
        result = await l5(ev, SessionContext(session_id="s"))
        assert result.verdict == Verdict.OK
        assert calls == []
    run(_go())


def test_l5_legacy_missing_operation_defaults_write():
    async def _go():
        l5 = L5TaskPermission(_AllowPerm())
        ev = _event({"tool": "read_file", "path": "C:\\work\\a.txt"},
                    type_=EventType.FS_WRITE_INTENT)
        result = await l5(ev, SessionContext(session_id="s"))
        assert result.verdict == Verdict.OK
    run(_go())