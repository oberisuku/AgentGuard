"""修复③：连接断开按实例清理回归测试。

用最小 WebSocket 桩构造 HubManager，验证：
  - 旧连接断开不删新连接（conns.get(agent) is not old_ws 时不清理）
  - 当前登记连接即本实例时才正常清理
"""
from app.hub import HubManager
from app.lease import LeaseStore


class FakeWS:
    def __init__(self, name):
        self.name = name


def make_hub():
    return HubManager(token="t", event_handler=None, lease=LeaseStore())


def test_old_conn_disconnect_keeps_new_conn():
    hub = make_hub()
    old = FakeWS("old")
    new = FakeWS("new")
    hub.conns["agent-x"] = new  # 新连接已覆盖登记
    hub._unregister("agent-x", old)  # 旧连接断开
    assert hub.conns.get("agent-x") is new


def test_current_conn_disconnect_cleans_up():
    hub = make_hub()
    cur = FakeWS("cur")
    hub.conns["agent-x"] = cur
    hub._unregister("agent-x", cur)
    assert "agent-x" not in hub.conns