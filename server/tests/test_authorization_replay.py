"""F-009 / M6：授权写入规范化与重放一致性测试。

覆盖：
- 相对路径授权写入 canonical，绝对路径重放仍 allow；
- Windows 大小写等价路径重放 allow；
- 跨会话不命中授权（退回规则 ask）；
- 跨操作不命中授权（basis 不是“授权放行”）；
- 无 path_canonical 的旧授权回退 legacy 匹配；
- glob 授权可覆盖子路径；
- M6：source=user 但未确认（confirmed=0）不生效。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.permission import PermissionService


def test_authorization_replay_relative_and_absolute(tmp_path):
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    store = AuditStore(str(tmp_path / "db.sqlite"))
    await store.init()
    await store.insert_task("t-1", "goal", "C:\\work", client_os="windows")
    await store.bind_session("s-1", "t-1", client_os="windows",
                             workspace_root="C:\\work")
    await store.bind_session("s-2", "t-1", client_os="windows",
                             workspace_root="C:\\work")
    # 规则只给只读；写操作需要追加授权
    await store.insert_permission("t-1", "C:\\work\\**", "read")

    svc = PermissionService(store)
    ctx = {"client_os": "windows", "workspace_root": "C:\\work"}

    # 相对路径授权写入时即算好 canonical（模拟 /authorize 的行为）
    auth_id = await store.insert_authorization(
        "t-1", "notes.txt", "s-1", "write", "agent_suggestion", "request",
        path_canonical="win32://c:/work/notes.txt",
        client_os="windows", workspace_root="C:\\work",
    )
    await store.confirm_authorization(auth_id, "admin")

    # 绝对路径重放：命中的是写入时的 canonical，而不是原始字符串
    absolute = await svc.check(
        "write", "C:\\work\\notes.txt", "s-1",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert absolute.decision == "allow"
    assert "授权放行" in absolute.basis

    # Windows 大小写等价路径：同一规范身份
    casefolded = await svc.check(
        "write", "c:/WORK/NOTES.TXT", "s-1",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert casefolded.decision == "allow"
    assert "授权放行" in casefolded.basis

    # 跨会话：授权只属于 s-1，s-2 只能按只读规则 → ask
    cross_session = await svc.check(
        "write", "C:\\work\\notes.txt", "s-2",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert cross_session.decision == "ask"

    # 跨操作：读操作命中规则，不命中写授权
    read_decision = await svc.check(
        "read", "C:\\work\\notes.txt", "s-1",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert read_decision.decision == "allow"
    assert "授权放行" not in read_decision.basis

    # glob 授权：写入 canonical 时保留通配符
    glob_id = await store.insert_authorization(
        "t-1", "docs/*", "s-1", "write", "agent_suggestion", "request",
        path_canonical="win32://c:/work/docs/*",
        client_os="windows", workspace_root="C:\\work",
    )
    await store.confirm_authorization(glob_id, "admin")
    globbed = await svc.check(
        "write", "C:\\work\\docs\\a.txt", "s-1",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert globbed.decision == "allow"
    assert "授权放行" in globbed.basis

    # M6：source=user 但未确认不生效（默认 legacy_auto_confirm=False）
    unconfirmed = await store.insert_authorization(
        "t-1", "unconfirmed.txt", "s-1", "write", "user", "自称用户")
    denied = await svc.check(
        "write", "C:\\work\\unconfirmed.txt", "s-1",
        request_ctx=ctx, strict=True, legacy_fallback=False)
    assert denied.decision == "ask"
    assert (await store.get_authorization(unconfirmed))["confirmed"] == 0

    # 旧授权（无 path_canonical）在 legacy 模式下仍可命中；旧行按 normalize_path 匹配
    legacy_id = await store.insert_authorization(
        "t-1", "C:\\work\\notes.txt", "s-1", "write", "user", "旧数据",
        legacy_auto_confirm=True)
    assert (await store.get_authorization(legacy_id))["confirmed"] == 1
    legacy = await svc.check("write", "notes.txt", "s-1")

    assert legacy.decision == "allow"