"""数据模型：用 Pydantic 定义事件和响应的结构。

Pydantic 的作用：
- 你用类型注解写一个类，它自动校验传入的 JSON 是否符合结构。
- 不符合就报错，符合就给你一个可点属性的对象。
- 这是 FastAPI 的标准做法，也相当于写了一份"数据契约"。

关键概念——"事件"：
AgentGuard 的核心数据流是"事件流"。Agent 每做一件事（编辑文件、调用工具、
发一条消息），Hook/采集器就产生一个 Event 发给服务端。服务端对事件流做
快照、校验、判定、熔断。
"""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """事件类型。用枚举避免拼写错误。"""
    MESSAGE_ADDED = "message_added"      # Agent 新增一条消息到上下文
    FILE_EDITED = "file_edited"          # Agent 编辑了某文件
    TOOL_CALLED = "tool_called"          # Agent 调用了某工具
    SESSION_START = "session_start"      # 会话开始
    SESSION_END = "session_end"          # 会话结束
    CONTEXT_SNAPSHOT = "context_snapshot"  # 上下文快照（周期性或事件触发）


class AgentSource(str, Enum):
    """事件来源：哪个 Agent 产生的。L1 走 MCP，L2 走进程旁路。"""
    CODEARTS = "codearts"    # L1：通过 Hook/MCP 接入，深度
    DSH = "dsh"              # L2：DeepSeek Harness，进程旁路接入
    CODEX = "codex"          # L2：后继版本
    UNKNOWN = "unknown"


class Message(BaseModel):
    """上下文里的一条消息。Merkle 树的叶节点就是它。"""
    role: str = Field(description="角色：user / assistant / system / tool")
    content: str = Field(description="消息内容")
    timestamp: float = Field(description="Unix 时间戳，秒")
    # 任意附加字段（如工具调用 id）。保持灵活。
    meta: dict[str, Any] = Field(default_factory=dict)


class Event(BaseModel):
    """核心事件结构。所有采集器都产出这个结构，服务端统一处理。"""
    session_id: str = Field(description="会话 ID，同一会话的事件归到一棵 Merkle 树")
    agent: AgentSource = Field(description="产生事件的 Agent")
    type: EventType
    timestamp: float
    # 事件载荷。不同 type 装不同内容，用 dict 保持开放。
    # 例如 FILE_EDITED 装 {"path": "...", "diff": "..."}，
    # MESSAGE_ADDED 装 {"message": {...}}。
    payload: dict[str, Any] = Field(default_factory=dict)


class Verdict(str, Enum):
    """规则引擎对一次事件的判定结果。"""
    OK = "ok"                # 正常
    SUSPICIOUS = "suspicious"  # 可疑但未熔断（记录告警）
    BLOCK = "block"          # 命中熔断，应阻止 Agent 继续


class AuditRecord(BaseModel):
    """审计记录：每个事件处理完都存一条，可溯源。"""
    id: int | None = None
    session_id: str
    agent: AgentSource
    type: EventType
    timestamp: float
    verdict: Verdict
    reason: str = Field(default="", description="判定理由，便于人看")
    payload: dict[str, Any] = Field(default_factory=dict)
    merkle_root: str | None = Field(default=None, description="处理后该会话的 Merkle 根哈希")


class RollbackRequest(BaseModel):
    """回滚请求：把某会话回滚到指定的可信快照。"""
    session_id: str
    snapshot_id: int