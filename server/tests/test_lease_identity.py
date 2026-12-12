"""F-012 / F-013 / D-4：租约编号、资源身份与根特判测试。

覆盖：
- Windows 大小写等价路径共用同一资源身份并互斥；
- 不同工作区同名相对路径不互斥（身份含绝对前缀）；
- lease_id 释放生效、未知 id 返回 False；
- 文件系统根下身份正确；
- 缺 client_os 且路径含 OS 特征 → LeasePathError（不静默按 posix）；
- 旧 acquire/release/status 语义不变；status 暴露 resource_identity/lease_id。
"""
import pytest

from app.lease import LeasePathError, LeaseStore
from app.pathutil import E_PATH_CONTEXT_REQUIRED, PathContext


def test_connection_heartbeat_and_expiry(monkeypatch):
    import app.lease as lease_module
    now = [100.0]
    monkeypatch.setattr(lease_module.time, "time", lambda: now[0])
    store = LeaseStore()
    ctx = PathContext("posix", "/work")
    _, _, lease_id = store.acquire_scoped(ctx, "a.txt", "call-one", "write", connection_id="one")
    now[0] = 120.0
    store.renew_ids("two", {lease_id})
    assert next(iter(store.status().values()))["holders"][0]["expire_at"] == 130.0
    store.renew_ids("one", {lease_id})
    now[0] = 140.0
    assert not store.acquire_scoped(ctx, "a.txt", "call-two", "write", connection_id="two")[0]
    now[0] = 151.0
    assert store.acquire_scoped(ctx, "a.txt", "call-two", "write", connection_id="two")[0]


def test_windows_case_equivalent_mutual_exclusion():
    store = LeaseStore()
    ctx = PathContext("windows", "C:\\work")
    granted, _exp, lease_id = store.acquire_scoped(
        ctx, "C:\\work\\A.txt", "s1", "write")
    assert granted is True
    assert lease_id

    denied, _exp2, _id2 = store.acquire_scoped(
        ctx, "c:/WORK/a.TXT", "s2", "write")
    assert denied is False


def test_different_workspace_same_relative_no_conflict():
    store = LeaseStore()
    ctx1 = PathContext("windows", "C:\\w1")
    ctx2 = PathContext("windows", "C:\\w2")
    assert store.acquire_scoped(ctx1, "notes.txt", "s1", "write")[0] is True
    assert store.acquire_scoped(ctx2, "notes.txt", "s2", "write")[0] is True


def test_release_by_id_and_unknown():
    store = LeaseStore()
    ctx = PathContext("windows", "C:\\work")
    _granted, _exp, lease_id = store.acquire_scoped(
        ctx, "C:\\work\\a.txt", "s1", "write")
    assert store.release_by_id(lease_id) is True
    assert store.release_by_id(lease_id) is False
    # 释放后其他 owner 可以拿
    assert store.acquire_scoped(ctx, "C:\\work\\a.txt", "s2", "write")[0] is True


def test_filesystem_root_identity():
    store = LeaseStore()
    ctx = PathContext("windows", "C:\\")
    granted, _exp, _id = store.acquire_scoped(ctx, "C:\\a.txt", "s1", "write")
    assert granted is True
    denied, _exp2, _id2 = store.acquire_scoped(
        ctx, "c:/A.TXT", "s2", "write")
    assert denied is False


def test_missing_client_os_with_os_feature_rejected():
    store = LeaseStore()
    with pytest.raises(LeasePathError) as error:
        store.acquire_scoped(PathContext(None), "C:\\work\\a.txt", "s1", "write")
    assert error.value.code == E_PATH_CONTEXT_REQUIRED


def test_legacy_acquire_release_status_unchanged():
    store = LeaseStore()
    granted, expires_at = store.acquire("notes.txt", "s1", "write")
    assert granted is True
    assert expires_at > 0
    assert "notes.txt" in store.status()
    assert store.release("notes.txt", "s1") is True
    assert store.status() == {}
    assert store.release("notes.txt", "s1") is False


def test_status_exposes_identity_and_lease_id():
    store = LeaseStore()
    ctx = PathContext("windows", "C:\\work")
    _granted, _exp, lease_id = store.acquire_scoped(
        ctx, "C:\\work\\a.txt", "s1", "write")
    snapshot = store.status()
    assert "win32://c:/work/a.txt" in snapshot
    entry = snapshot["win32://c:/work/a.txt"]
    assert entry["resource_identity"] == "win32://c:/work/a.txt"
    assert entry["holders"][0]["lease_id"] == lease_id
