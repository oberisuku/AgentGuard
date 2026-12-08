r"""F-002 / M1 / M1a / M2 / M3：规范路径身份回归测试。

覆盖：
- 盘符绝对路径不被拼进任务根；UNC 保留；`\\?\` 剥离；
- Windows 大小写等价路径生成同一身份；POSIX 保留大小写；
- C:foo 盘符相对拒绝；声明 OS 与路径形态冲突拒绝；
- 无 client_os 时纯相对 / 盘符 / UNC / 前导斜杠 / 反斜杠全部拒绝（不默认 posix）；
- 文件系统根（`/`、`C:\\`）下不误判逃逸；`/repo` 不匹配 `/repos`；
- M1a：请求 / 绑定 / 任务三种来源解析到同一身份；
- strict 裁决：盘符绝对路径在根内放行、根外拒绝、无上下文拒绝。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.pathutil import (
    E_PATH_CONTEXT_REQUIRED,
    E_PATH_DRIVE_RELATIVE,
    E_PATH_ESCAPE,
    E_PATH_OS_MISMATCH,
    PathContext,
    PathError,
    canonicalize,
    is_within,
    resolve_path_context,
)
from app.permission import Decision, PermissionService
from app.models import AgentSource, Event, EventType, Verdict
from app.rules.engine import SessionContext
from app.rules.l5_task_permission import L5TaskPermission


def test_windows_drive_absolute_not_joined_to_root():
    ctx = PathContext("windows", "C:\\work")
    r = canonicalize("C:\\work\\a.txt", ctx)
    assert r.error_code is None
    # 关键：不是 win32://c:/work/C:/work/a.txt，盘符路径没有被拼根
    assert r.identity == "win32://c:/work/a.txt"
    assert r.path == "C:/work/a.txt"


def test_windows_case_equivalent_same_identity():
    ctx = PathContext("windows", "C:\\work")
    a = canonicalize("C:\\work\\A.TXT", ctx)
    b = canonicalize("c:/WORK/a.txt", ctx)
    assert a.identity == b.identity == "win32://c:/work/a.txt"


def test_unc_kept_and_device_prefix_stripped():
    ctx = PathContext("windows", "C:\\work")
    unc = canonicalize("\\\\server\\share\\a.txt", ctx)
    assert unc.identity == "win32:////server/share/a.txt"
    device = canonicalize("\\\\?\\C:\\work\\a.txt", ctx)
    assert device.identity == "win32://c:/work/a.txt"


def test_posix_case_sensitive():
    ctx = PathContext("posix", "/repo")
    upper = canonicalize("/repo/A.txt", ctx)
    lower = canonicalize("/repo/a.txt", ctx)
    assert upper.identity == "posix:///repo/A.txt"
    assert lower.identity == "posix:///repo/a.txt"
    assert upper.identity != lower.identity


def test_drive_relative_rejected():
    r = canonicalize("C:foo", PathContext("windows", "C:\\work"))
    assert r.error_code == E_PATH_DRIVE_RELATIVE


def test_os_declaration_mismatch_rejected():
    assert canonicalize("C:\\work\\a.txt", PathContext("posix", "/repo")).error_code \
        == E_PATH_OS_MISMATCH
    assert canonicalize("/repo/a", PathContext("windows", "C:\\work")).error_code \
        == E_PATH_OS_MISMATCH
    assert canonicalize("/C:/a", PathContext("windows", "C:\\work")).error_code \
        == E_PATH_OS_MISMATCH


def test_missing_client_os_all_os_features_rejected():
    """M1：缺上下文时，任何带 OS 特征的路径都不能猜 posix。"""
    for raw in ("C:\\work\\a.txt", "c:/work/a.txt", "\\\\server\\share\\a",
                "/repo/a", "a\\b"):
        r = canonicalize(raw, PathContext(None))
        assert r.error_code == E_PATH_CONTEXT_REQUIRED, raw


def test_missing_client_os_pure_relative_also_rejected():
    """M1a：纯相对路径也不能默认 posix 生成身份。"""
    r = canonicalize("README.md", PathContext(None))
    assert r.error_code == E_PATH_CONTEXT_REQUIRED


def test_filesystem_root_not_escape():
    ctx_posix = PathContext("posix", "/")
    root_posix = canonicalize("/", ctx_posix)
    assert is_within(canonicalize("/etc/passwd", ctx_posix).identity, root_posix.identity)

    ctx_win = PathContext("windows", "C:\\")
    root_win = canonicalize("C:\\", ctx_win)
    assert is_within(canonicalize("C:\\work\\a.txt", ctx_win).identity, root_win.identity)


def test_repo_boundary_not_prefix_match():
    assert is_within("posix:///repo/a", "posix:///repo")
    assert not is_within("posix:///repos/a", "posix:///repo")


def test_escape_outside_root_by_is_within():
    ctx = PathContext("windows", "C:\\work")
    root = canonicalize("C:\\work", ctx)
    outside = canonicalize("..\\..\\etc", ctx)
    assert not is_within(outside.identity, root.identity)


def test_4kb_path_and_stable_identity():
    long_path = "C:\\work\\" + ("a" * 4000) + ".txt"
    ctx = PathContext("windows", "C:\\work")
    first = canonicalize(long_path, ctx)
    second = canonicalize(long_path, ctx)
    assert first.identity == second.identity
    assert first.identity.startswith("win32://c:/work/")


def test_m1a_identity_consistent_across_request_forms():
    """同一文件在请求 / 绑定 / 任务三种来源下必须生成同一身份。"""
    ctx_request = resolve_path_context(
        {"client_os": "windows", "workspace_root": "C:\\work"}, None, None)
    ctx_binding = resolve_path_context(
        None, {"client_os": "windows", "workspace_root": "C:\\work"}, None)
    ctx_task = resolve_path_context(
        None, None, {"client_os": "windows", "work_dir": "C:\\work"})
    assert all(isinstance(c, PathContext) for c in (ctx_request, ctx_binding, ctx_task))

    identities = {
        canonicalize("C:\\work\\notes.txt", ctx_request).identity,
        canonicalize("notes.txt", ctx_binding).identity,
        canonicalize("notes.txt", ctx_task).identity,
    }
    assert identities == {"win32://c:/work/notes.txt"}


def test_m1a_no_source_returns_error():
    err = resolve_path_context(None, None, None)
    assert not isinstance(err, PathContext)
    assert err.error_code == E_PATH_CONTEXT_REQUIRED


def test_m1a_source_precedence():
    ctx = resolve_path_context(
        {"client_os": "windows"}, {"client_os": "posix"}, {"client_os": "posix"})
    assert ctx.os_family == "windows"
    ctx2 = resolve_path_context(None, {"client_os": "posix"}, {"client_os": "windows"})
    assert ctx2.os_family == "posix"


def test_strict_check_drive_absolute_inside_and_outside_root(tmp_path):
    async def _go():
        store = AuditStore(str(tmp_path / "db.sqlite"))
        await store.init()
        await store.insert_task("t-1", "goal", "C:\\work", client_os="windows")
        await store.insert_permission("t-1", "C:\\work\\**", "write")
        await store.bind_session("s-1", "t-1")
        svc = PermissionService(store)
        ctx = {"client_os": "windows", "workspace_root": "C:\\work"}

        inside = await svc.check(
            "write", "C:\\work\\notes.txt", "s-1",
            request_ctx=ctx, strict=True, legacy_fallback=False)
        assert inside.decision == "allow", inside

        outside = await svc.check(
            "write", "C:\\other\\notes.txt", "s-1",
            request_ctx=ctx, strict=True, legacy_fallback=False)
        assert outside.decision == "deny"
        assert outside.error_code == E_PATH_ESCAPE

    run(_go())


def test_strict_check_missing_context_rejected(tmp_path):
    async def _go():
        store = AuditStore(str(tmp_path / "db.sqlite"))
        await store.init()
        await store.insert_task("t-1", "goal", "C:\\work")
        await store.insert_permission("t-1", "C:\\work\\**", "write")
        await store.bind_session("s-1", "t-1")
        svc = PermissionService(store)

        d = await svc.check(
            "write", "C:\\work\\notes.txt", "s-1",
            strict=True, legacy_fallback=False)
        assert d.decision == "deny"
        assert d.error_code == E_PATH_CONTEXT_REQUIRED

    run(_go())

def test_l5_ws_strict_context_does_not_fallback():
    """WS/B 档许可带 strict_context 时，不得因缺 client_os 回退 posix。"""
    async def _go():
        seen = {}

        class _Recorder:
            async def check(self, operation, path, session_id, **kwargs):
                seen.update(kwargs)
                return Decision("deny", "path context")

        ev = Event(
            session_id="s", agent=AgentSource.DSH,
            type=EventType.TOOL_PRE_EXECUTE, timestamp=1.0,
            payload={"tool": "read_file", "path": "C:\\work\\a.txt",
                     "operation": "read", "strict_context": True},
        )
        result = await L5TaskPermission(_Recorder())(
            ev, SessionContext(session_id="s"))
        assert result.verdict == Verdict.BLOCK
        assert seen["strict"] is True
        assert seen["legacy_fallback"] is False

    run(_go())