"""L4 行为规则大小写一致判定回归测试。

覆盖 design.md 任务 3.3 的 6 类场景：小写令牌命中混合大小写特征、
大写工具名命中黑名单、空令牌跳过、非字符串令牌忽略、白名单大小写归一、
真实规则文件特征覆盖（守护 Remove-Item / Invoke-WebRequest）。

说明：L4Behavior.__call__ 为 async 签名但内部纯同步（无 await 点）。
本环境（沙箱）禁止 localhost socket 连接，asyncio 事件循环创建 self-pipe
会失败（WinError 10051），故用协程 send(None) 直接驱动到底，不依赖事件循环。
"""
from pathlib import Path

import yaml

from app.models import AgentSource, Event, EventType, Verdict
from app.rules.engine import SessionContext
from app.rules.l4_behavior import L4Behavior


def make_event(tool="", risk_tokens=None, destructive=False,
               etype=EventType.TOOL_PRE_EXECUTE):
    payload = {"tool": tool}
    if risk_tokens is not None:
        payload["risk_tokens"] = risk_tokens
    if destructive:
        payload["destructive"] = True
    return Event(session_id="s1", agent=AgentSource.CODEARTS,
                 type=etype, timestamp=0.0, payload=payload)


def write_rules(tmp_path, data):
    p = tmp_path / "rules.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return str(p)


def run(coro):
    """驱动内部无 await 的协程并返回结果，不依赖事件循环。"""
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value
    raise AssertionError("coroutine yielded unexpectedly; L4Behavior 应无 await 点")


def test_lowercase_token_hits_mixed_case_feature(tmp_path):
    rules = write_rules(tmp_path, {"dangerous_tokens": ["Remove-Item"]})
    l4 = L4Behavior(rules)
    res = run(l4(make_event(risk_tokens=["remove-item"]), SessionContext(session_id="s1")))
    assert res.verdict == Verdict.BLOCK
    assert "remove-item" in res.reason


def test_uppercase_tool_hits_blocklist(tmp_path):
    rules = write_rules(tmp_path, {"blocked_tools": ["rm"]})
    l4 = L4Behavior(rules)
    for tool in ("RM", "Rm", "rM"):
        res = run(l4(make_event(tool=tool), SessionContext(session_id="s1")))
        assert res.verdict == Verdict.BLOCK, tool
        assert tool in res.reason  # reason 保留原始工具名


def test_empty_tokens_not_blocked(tmp_path):
    rules = write_rules(tmp_path, {"dangerous_tokens": ["rm"]})
    l4 = L4Behavior(rules)
    res = run(l4(make_event(risk_tokens=[]), SessionContext(session_id="s1")))
    assert res.verdict == Verdict.OK


def test_non_string_tokens_ignored(tmp_path):
    rules = write_rules(tmp_path, {"dangerous_tokens": ["rm"]})
    l4 = L4Behavior(rules)
    res = run(l4(make_event(risk_tokens=[123, None, {"x": 1}]), SessionContext(session_id="s1")))
    assert res.verdict == Verdict.OK


def test_whitelist_case_insensitive(tmp_path):
    rules = write_rules(tmp_path, {"allowed_tools": ["read_file"]})
    l4 = L4Behavior(rules)
    ok = run(l4(make_event(tool="READ_FILE"), SessionContext(session_id="s1")))
    blocked = run(l4(make_event(tool="rm"), SessionContext(session_id="s1")))
    assert ok.verdict == Verdict.OK
    assert blocked.verdict == Verdict.BLOCK


def test_real_rules_file_features_covered():
    rules_path = Path(__file__).resolve().parents[2] / "extension" / "rules" / "agentguard.yaml"
    l4 = L4Behavior(str(rules_path))
    assert "remove-item" in l4.dangerous_tokens
    assert "invoke-webrequest" in l4.dangerous_tokens
    res = run(l4(make_event(risk_tokens=["remove-item"]), SessionContext(session_id="s1")))
    assert res.verdict == Verdict.BLOCK
    res2 = run(l4(make_event(risk_tokens=["invoke-webrequest"]), SessionContext(session_id="s1")))
    assert res2.verdict == Verdict.BLOCK