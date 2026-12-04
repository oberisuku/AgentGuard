"""审计依据隔离回归测试。

覆盖：文件事件产生 permission_decision 后，紧跟非文件事件（message_added），
非文件事件审计记录中 task_id / permission_basis / authorization_source 均为 None。
"""
from _sandbox_loop import run

from app.audit import AuditStore
from app.config import settings
from app.models import AgentSource, Event, EventType
from app.permission import PermissionService
from app.rules import L1Structure, L2Hash, L4Behavior, L5TaskPermission, RuleEngine

import app.main as m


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


def test_nonfile_event_no_permission_trace(tmp_path):
    _rebuild(tmp_path)
    run(_scenario(tmp_path))


async def _scenario(tmp_path):
    await m.store.init()
    await m.store.insert_task("t-1", "goal", "/repo")
    await m.store.insert_permission("t-1", "/repo/**", "write")
    await m.store.bind_session("s-1", "t-1")

    # 文件事件：命中权限规则，产生 permission_decision
    file_ev = Event(session_id="s-1", agent=AgentSource.DSH,
                    type=EventType.FS_WRITE_INTENT, timestamp=1.0,
                    payload={"path": "/repo/src/a.py"})
    await m.process_event(file_ev)

    # 非文件事件：不应残留上一文件事件的溯源字段
    msg_ev = Event(session_id="s-1", agent=AgentSource.DSH,
                   type=EventType.MESSAGE_ADDED, timestamp=2.0,
                   payload={"message": {"role": "user", "content": "hi", "timestamp": 2.0}})
    await m.process_event(msg_ev)

    audit = await m.store.list_audit("s-1", limit=1)  # 最新一条是 message_added
    assert audit[0]["type"] == "message_added"
    assert audit[0]["task_id"] is None
    assert audit[0]["permission_basis"] is None
    assert audit[0]["authorization_source"] is None

def test_l4_block_file_event_no_permission_trace(tmp_path):
    _rebuild(tmp_path)
    run(_l4_block_scenario(tmp_path))


async def _l4_block_scenario(tmp_path):
    await m.store.init()
    await m.store.insert_task("t-1", "goal", "/repo")
    await m.store.insert_permission("t-1", "/repo/**", "write")
    await m.store.bind_session("s-1", "t-1")

    # 第一个文件事件：命中权限规则，产生 permission_decision（含 task_id/basis）
    ok_ev = Event(session_id="s-1", agent=AgentSource.DSH,
                  type=EventType.FS_WRITE_INTENT, timestamp=1.0,
                  payload={"path": "/repo/src/a.py"})
    await m.process_event(ok_ev)

    # 第二个文件事件：命中 L4 敏感路径（.env），L4 BLOCK 短路、L5 不运行
    block_ev = Event(session_id="s-1", agent=AgentSource.DSH,
                     type=EventType.FS_WRITE_INTENT, timestamp=2.0,
                     payload={"path": "/repo/.env"})
    r = await m.process_event(block_ev)
    assert r["verdict"] == "block"

    audit = await m.store.list_audit("s-1", limit=1)  # 最新一条是 block_ev
    assert audit[0]["type"] == "fs_write_intent"
    assert audit[0]["task_id"] is None
    assert audit[0]["permission_basis"] is None
    assert audit[0]["authorization_source"] is None