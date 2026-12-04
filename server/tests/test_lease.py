"""租约多读者互斥 / 续约 / 释放回归测试。

覆盖 design.md 任务 3.2 的 8 类场景：多读者共存、A 释放后写仍被拒、
按 owner 粒度续约、按持有者粒度过期、同 owner 续约不重复登记、越权释放、
写独占期间读写均拒、全部失效后写授予。
"""
import time

from app.lease import LeaseStore


def holders(store, path):
    return store.status().get(path, {}).get("holders", [])


def holder_expire(store, path, owner):
    for h in holders(store, path):
        if h["owner"] == owner:
            return h["expire_at"]
    return None


def test_readers_coexist_with_independent_expiry():
    store = LeaseStore()
    ok_a, exp_a = store.acquire("P", "A", "read", ttl_ms=10000)
    ok_b, exp_b = store.acquire("P", "B", "read", ttl_ms=20000)
    assert ok_a is True and ok_b is True
    assert len(holders(store, "P")) == 2
    assert holder_expire(store, "P", "A") == exp_a
    assert holder_expire(store, "P", "B") == exp_b
    assert exp_b > exp_a  # 到期时间独立，互不覆盖


def test_release_one_reader_keeps_write_blocked():
    store = LeaseStore()
    store.acquire("P", "A", "read")
    store.acquire("P", "B", "read")
    assert store.release("P", "A") is True
    assert len(holders(store, "P")) == 1
    assert holders(store, "P")[0]["owner"] == "B"
    granted, expires = store.acquire("P", "C", "write")
    assert granted is False
    assert expires == 0.0


def test_renew_owner_granular():
    store = LeaseStore()
    store.acquire("P", "A", "read", ttl_ms=10000)
    store.acquire("P", "B", "read", ttl_ms=10000)
    before_a = holder_expire(store, "P", "A")
    before_b = holder_expire(store, "P", "B")
    n = store.renew_owner("B", ttl_ms=20000)
    assert n == 1
    assert holder_expire(store, "P", "B") > before_b
    assert holder_expire(store, "P", "A") == before_a


def test_expire_per_holder():
    store = LeaseStore(default_ttl_s=30.0)
    store.acquire("P", "A", "read", ttl_ms=100)     # 0.1s 后过期
    store.acquire("P", "B", "read", ttl_ms=2000)    # 2s 后过期
    time.sleep(0.3)
    store._expire()
    assert holder_expire(store, "P", "A") is None   # A 已过期
    assert holder_expire(store, "P", "B") is not None  # B 保留
    time.sleep(2.0)
    store._expire()
    assert holders(store, "P") == []                # 全部过期
    assert store.acquire("P", "C", "write")[0] is True


def test_same_owner_renew_not_duplicate():
    store = LeaseStore()
    store.acquire("P", "A", "read", ttl_ms=1000)
    _, exp2 = store.acquire("P", "A", "read", ttl_ms=2000)
    assert len(holders(store, "P")) == 1
    assert holder_expire(store, "P", "A") == exp2


def test_release_unauthorized_returns_false():
    store = LeaseStore()
    store.acquire("P", "A", "read")
    assert store.release("P", "B") is False
    assert store.release("X", "A") is False
    assert len(holders(store, "P")) == 1


def test_write_exclusive_blocks_read_and_write():
    store = LeaseStore()
    assert store.acquire("P", "A", "write")[0] is True
    assert store.acquire("P", "B", "read")[0] is False
    assert store.acquire("P", "B", "write")[0] is False
    assert store.release("P", "A") is True
    assert store.acquire("P", "B", "read")[0] is True


def test_write_granted_after_all_released():
    store = LeaseStore()
    store.acquire("P", "A", "read")
    store.acquire("P", "B", "read")
    store.release("P", "A")
    store.release("P", "B")
    assert store.acquire("P", "C", "write")[0] is True


def test_invalid_mode_rejected():
    store = LeaseStore()
    granted, expires = store.acquire("P", "A", "append")
    assert granted is False
    assert expires == 0.0
    assert store.status() == {}

def _holder_map(store, path):
    return {h["owner"]: h for h in holders(store, path)}


def test_read_upgrade_write_blocked_when_other_reader():
    store = LeaseStore()
    assert store.acquire("P", "A", "read", ttl_ms=10000)[0] is True
    assert store.acquire("P", "B", "read", ttl_ms=20000)[0] is True
    a_exp = holder_expire(store, "P", "A")
    b_exp = holder_expire(store, "P", "B")

    granted, expires = store.acquire("P", "A", "write", ttl_ms=30000)
    assert granted is False
    assert expires == 0.0

    # 双方 mode / expire_at 均保持不变（升级被拒不改原记录）
    m = _holder_map(store, "P")
    assert m["A"]["mode"] == "read"
    assert m["B"]["mode"] == "read"
    assert m["A"]["expire_at"] == a_exp
    assert m["B"]["expire_at"] == b_exp


def test_read_upgrade_write_ok_when_sole_holder():
    store = LeaseStore()
    assert store.acquire("P", "A", "read", ttl_ms=10000)[0] is True

    granted, expires = store.acquire("P", "A", "write", ttl_ms=30000)
    assert granted is True
    assert expires > 0.0
    m = _holder_map(store, "P")
    assert len(m) == 1
    assert m["A"]["mode"] == "write"


def test_upgrade_rejected_keeps_other_reader():
    store = LeaseStore()
    store.acquire("P", "A", "read", ttl_ms=10000)
    store.acquire("P", "B", "read", ttl_ms=10000)
    assert store.acquire("P", "A", "write")[0] is False

    # B 读锁仍可正常续约
    before = holder_expire(store, "P", "B")
    assert store.acquire("P", "B", "read", ttl_ms=20000)[0] is True
    assert holder_expire(store, "P", "B") > before

    # B 仍可正常释放
    assert store.release("P", "B") is True
    assert len(holders(store, "P")) == 1

def test_equivalent_paths_share_lease_key():
    store = LeaseStore()
    assert store.acquire("/a/./b/../c", "A", "write")[0] is True
    # 等价路径同一键：不同 owner 申请 write 被拒
    assert store.acquire("/a/c", "B", "write")[0] is False
    # 状态中仅出现一个归一化键
    status = store.status()
    assert "/a/c" in status
    assert "/a/./b/../c" not in status
    # 释放等价路径也能命中同一键
    assert store.release("/a/./b/../c", "A") is True
    assert store.status() == {}


def test_equivalent_paths_read_write_conflict():
    store = LeaseStore()
    assert store.acquire("a/../a/b", "A", "read")[0] is True
    assert store.acquire("a/b", "B", "write")[0] is False