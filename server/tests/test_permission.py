"""创新点一：任务绑定权限裁决回归测试。

覆盖：最长前缀匹配、deny 拒绝、read-only 越权写 ask、授权后放行、审计字段落库、
三重约束（跨会话/跨操作不命中）、确认门控（未确认建议不生效/确认后生效）、
存量缺字段授权不命中、越界路径 deny、验收场景。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, Event, EventType, Verdict
from app.permission import Decision, PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine
from app.rules.engine import SessionContext
from app.rules.l5_task_permission import L5TaskPermission

import app.main as m


S = "s-1"


# ---- resolve 纯函数 ----

def test_resolve_longest_prefix_overrides():
    perms = [
        {"path": "/repo/**", "level": "write"},
        {"path": "/repo/backend/auth.py", "level": "deny"},
    ]
    deny = PermissionService.resolve("write", "/repo/backend/auth.py", perms, [], "t-1", S)
    assert deny.decision == "deny"
    allow = PermissionService.resolve("write", "/repo/frontend/src/a.tsx", perms, [], "t-1", S)
    assert allow.decision == "allow"


def test_resolve_deny():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, [], "t-1", S)
    assert d.decision == "deny"
    assert d.task_id == "t-1"


def test_resolve_readonly_write_asks():
    perms = [{"path": "/repo/frontend/**", "level": "read"}]
    ask = PermissionService.resolve("write", "/repo/frontend/src/a.tsx", perms, [], "t-1", S)
    assert ask.decision == "ask"
    ok = PermissionService.resolve("read", "/repo/frontend/src/a.tsx", perms, [], "t-1", S)
    assert ok.decision == "allow"


def test_resolve_authorization_overrides_deny():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "user",
              "session_id": S, "operation": "write", "confirmed": 1}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", S)
    assert d.decision == "allow"
    assert d.authorization_source == "user"


def test_resolve_no_match_default_deny():
    perms = [{"path": "/repo/frontend/**", "level": "write"}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, [], "t-1", S)
    assert d.decision == "deny"


# ---- 三重约束 + 确认门控 ----

def test_resolve_cross_session_not_matched():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "user",
              "session_id": "s-A", "operation": "read", "confirmed": 1}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", "s-B")
    assert d.decision == "deny"  # 会话 B 的 write 不命中会话 A 的 read 授权


def test_resolve_cross_operation_not_matched():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "user",
              "session_id": S, "operation": "read", "confirmed": 1}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", S)
    assert d.decision == "deny"  # read 授权不覆盖 write 请求


def test_resolve_unconfirmed_suggestion_not_matched():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "agent_suggestion",
              "session_id": S, "operation": "write", "confirmed": 0}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", S)
    assert d.decision == "deny"  # 未确认建议不生效


def test_resolve_confirmed_suggestion_matched():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "agent_suggestion",
              "session_id": S, "operation": "write", "confirmed": 1}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", S)
    assert d.decision == "allow"  # 确认后生效


def test_resolve_legacy_missing_fields_not_matched():
    perms = [{"path": "/repo/backend/**", "level": "deny"}]
    auths = [{"path": "/repo/backend/auth.py", "source": "user",
              "session_id": None, "operation": None, "confirmed": 0}]
    d = PermissionService.resolve("write", "/repo/backend/auth.py", perms, auths, "t-1", S)
    assert d.decision == "deny"  # 存量缺 session_id/operation 授权不命中


# ---- check 集成 ----

def test_check_deny_and_unbound(tmp_path):
    run(_check_scenario(tmp_path))


async def _check_scenario(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_task("t-1", "goal", "/repo")
    await store.insert_permission("t-1", "/repo/frontend/**", "write")
    await store.insert_permission("t-1", "/repo/backend/auth.py", "deny")
    await store.bind_session("s-1", "t-1")
    svc = PermissionService(store)

    denied = await svc.check("write", "/repo/backend/auth.py", "s-1")
    assert denied.decision == "deny"
    assert denied.task_id == "t-1"

    unbound = await svc.check("write", "/repo/backend/auth.py", "s-other")
    assert unbound.decision == "allow"


def test_check_escape_deny(tmp_path):
    run(_check_escape(tmp_path))


async def _check_escape(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_task("t-1", "goal", "/repo")
    await store.insert_permission("t-1", "/repo/**", "write")
    await store.bind_session("s-1", "t-1")
    svc = PermissionService(store)

    escaped = await svc.check("write", "/repo/../../etc/passwd", "s-1")
    assert escaped.decision == "deny"
    assert "越界" in escaped.basis


def test_check_relative_path_resolved(tmp_path):
    run(_check_relative(tmp_path))


async def _check_relative(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_task("t-1", "goal", "/repo")
    await store.insert_permission("t-1", "/repo/**", "write")
    await store.bind_session("s-1", "t-1")
    svc = PermissionService(store)

    allowed = await svc.check("write", "README.md", "s-1")
    assert allowed.decision == "allow"

    escaped = await svc.check("write", "../etc/passwd", "s-1")
    assert escaped.decision == "deny"
    assert "越界" in escaped.basis


def test_check_absolute_path_unchanged(tmp_path):
    run(_check_absolute(tmp_path))


async def _check_absolute(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_task("t-1", "goal", "/repo")
    await store.insert_permission("t-1", "/repo/**", "write")
    await store.bind_session("s-1", "t-1")
    svc = PermissionService(store)

    escaped = await svc.check("write", "/repo/../../etc/passwd", "s-1")
    assert escaped.decision == "deny"
    assert "越界" in escaped.basis

    boundary = await svc.check("write", "/repos", "s-1")
    assert boundary.decision == "deny"

    allowed = await svc.check("write", "/repo/src/a.py", "s-1")
    assert allowed.decision == "allow"


# ---- L5 映射 ----

class _FakePerm:
    def __init__(self, decision):
        self._d = decision

    async def check(self, operation, path, session_id, **kwargs):
        return self._d


def _file_event():
    return Event(session_id="s1", agent=AgentSource.DSH,
                 type=EventType.FS_WRITE_INTENT, timestamp=1.0,
                 payload={"path": "/repo/backend/auth.py"})


def _l5(decision):
    async def _go():
        l5 = L5TaskPermission(_FakePerm(decision))
        return await l5(_file_event(), SessionContext(session_id="s1"))
    return run(_go())


def test_l5_deny_maps_to_block():
    assert _l5(Decision("deny", "x")).verdict == Verdict.BLOCK


def test_l5_ask_maps_to_suspicious():
    assert _l5(Decision("ask", "x")).verdict == Verdict.SUSPICIOUS


def test_l5_allow_maps_to_ok():
    assert _l5(Decision("allow", "x")).verdict == Verdict.OK


def test_l5_nonfile_ok():
    async def _go():
        l5 = L5TaskPermission(_FakePerm(Decision("deny", "x")))
        ev = Event(session_id="s1", agent=AgentSource.DSH,
                   type=EventType.MESSAGE_ADDED, timestamp=1.0,
                   payload={"message": {"role": "user", "content": "hi", "timestamp": 1.0}})
        ctx = SessionContext(session_id="s1")
        return await l5(ev, ctx)
    assert run(_go()).verdict == Verdict.OK


def test_l5_command_tool_skips():
    async def _go():
        calls = []

        class RecordingPerm:
            async def check(self, operation, path, session_id, **kwargs):
                calls.append((operation, path))
                return Decision("deny", "x")

        l5 = L5TaskPermission(RecordingPerm())
        ev = Event(session_id="s1", agent=AgentSource.DSH,
                   type=EventType.TOOL_PRE_EXECUTE, timestamp=1.0,
                   payload={"tool": "bash"})
        ctx = SessionContext(session_id="s1")
        res = await l5(ev, ctx)
        assert res.verdict == Verdict.OK
        assert ctx.extra.get("permission_decision") is None
        assert calls == []
    run(_go())


def test_l5_command_tool_with_path_skips():
    async def _go():
        l5 = L5TaskPermission(_FakePerm(Decision("deny", "x")))
        ev = Event(session_id="s1", agent=AgentSource.DSH,
                   type=EventType.TOOL_PRE_EXECUTE, timestamp=1.0,
                   payload={"tool": "bash", "path": "/etc/x"})
        ctx = SessionContext(session_id="s1")
        res = await l5(ev, ctx)
        assert res.verdict == Verdict.OK
        assert ctx.extra.get("permission_decision") is None
    run(_go())


# ---- 验收场景 + 审计字段落库 ----

def _rebuild(tmp_path):
    m.store = AuditStore(str(tmp_path / "db.sqlite"))
    m.permission_service = PermissionService(m.store)
    m.engine = RuleEngine(layers=[
        L1Structure(),
        L2Hash(),
        L4Behavior(rules_path=f"{settings.rules_dir}/agentguard.yaml"),
        L5TaskPermission(m.permission_service),
    ])
    m.sessions.clear()


def test_acceptance_scenario(tmp_path):
    _rebuild(tmp_path)
    run(_acceptance(tmp_path))


async def _acceptance(tmp_path):
    await m.store.init()
    await m.store.insert_task("t-1001", "修改登录页面", "/repo")
    await m.store.insert_permission("t-1001", "/repo/frontend/**", "write")
    await m.store.insert_permission("t-1001", "/repo/backend/auth.py", "deny")
    await m.store.bind_session("s-1", "t-1001")

    ev = Event(session_id="s-1", agent=AgentSource.DSH,
               type=EventType.FS_WRITE_INTENT, timestamp=1.0,
               payload={"path": "/repo/backend/auth.py"})
    r = await m.process_event(ev)
    assert r["verdict"] == "block"

    audit = await m.store.list_audit("s-1", limit=1)
    assert audit[0]["task_id"] == "t-1001"
    assert audit[0]["permission_basis"] and "禁止" in audit[0]["permission_basis"]

    # 追加授权后重试放行
    await m.store.insert_authorization("t-1001", "/repo/backend/auth.py",
                                       "s-1", "write", "user", "用户确认",
                                       legacy_auto_confirm=True)
    ev2 = Event(session_id="s-1", agent=AgentSource.DSH,
                type=EventType.FS_WRITE_INTENT, timestamp=2.0,
                payload={"path": "/repo/backend/auth.py"})
    r2 = await m.process_event(ev2)
    assert r2["verdict"] == "ok"

    audit2 = await m.store.list_audit("s-1", limit=1)
    assert audit2[0]["authorization_source"] == "user"