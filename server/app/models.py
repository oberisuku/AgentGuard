"""数据模型：用 Pydantic 定义事件和响应的结构。

Pydantic 的作用：
- 你用类型注解写一个类，它自动校验传入的 JSON 是否符合结构。
- 不符合就报错，符合就给你一个可点属性的对象。
- 这是 FastAPI 的标准做法，也相当于写了一份"数据契约"。

关键概念——"事件"：
AgentGuard 的核心数据流是"事件流"。Agent 每做一件事（编辑文件、调用工具、
发一条消息），Hook/采集器/插件就产生一个 Event 发给服务端。服务端对事件流做
快照、校验、判定、熔断。
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from .auth import Principal


class EventType(str, Enum):
    """事件类型。用枚举避免拼写错误。

    基础类型（L2 旁路 / CodeArts Hook 早期版）：
      MESSAGE_ADDED   新增一条消息到上下文（Merkle 树叶子）
      FILE_EDITED     编辑了某文件
      TOOL_CALLED     调用了某工具（已发生）
      SESSION_START   会话开始
      SESSION_END     会话结束
      CONTEXT_SNAPSHOT 上下文快照

    DSH 插件接入新增（2026-12-01，见 docs/handoff/DSH_PLUGIN_HANDOFF.md §4）：
      TOOL_PRE_EXECUTE 工具即将执行（B 档许可；也可走 WS permit_request）
      TOOL_RESULT      工具返回后
      FS_WRITE_INTENT  文件写意图
      APPROVAL_ASKED   触发审批
      APPROVAL_DECIDED 审批结果
      AGENT_STATUS     回合开始/结束等状态
    """
    MESSAGE_ADDED = "message_added"
    FILE_EDITED = "file_edited"
    TOOL_CALLED = "tool_called"
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    CONTEXT_SNAPSHOT = "context_snapshot"
    # --- DSH 接入新增 ---
    TOOL_PRE_EXECUTE = "tool_pre_execute"
    TOOL_RESULT = "tool_result"
    FS_WRITE_INTENT = "fs_write_intent"
    APPROVAL_ASKED = "approval_asked"
    APPROVAL_DECIDED = "approval_decided"
    AGENT_STATUS = "agent_status"
    ROLLBACK_RESULT = "rollback_result"


class AgentSource(str, Enum):
    """事件来源：哪个 Agent 产生的。

    CODEARTS = L1 深（Hook/MCP）
    DSH      = L1 深（Cordis 插件）——2026-12-01 起不再是 L2 旁路
    CODEX    = L2 广（进程旁路，后继）
    """
    CODEARTS = "codearts"
    DSH = "dsh"
    CODEX = "codex"
    UNKNOWN = "unknown"


class Message(BaseModel):
    """上下文里的一条消息。Merkle 树的叶节点就是它。"""
    role: str = Field(description="角色：user / assistant / system / tool")
    content: str = Field(description="消息内容")
    timestamp: float = Field(description="Unix 时间戳，秒")
    # 任意附加字段（如工具调用 id）。保持灵活。
    meta: dict[str, Any] = Field(default_factory=dict)


class Event(BaseModel):
    """核心事件结构。所有采集器/插件都产出这个结构，服务端统一处理。"""
    session_id: str = Field(description="会话 ID，同一会话的事件归到一棵 Merkle 树")
    agent: AgentSource = Field(description="产生事件的 Agent")
    type: EventType
    timestamp: float
    # 事件载荷。不同 type 装不同内容，用 dict 保持开放。
    # MESSAGE_ADDED 可带 "expected_prev_root" 做链式完整性校验（见 l2_hash.py）。
    payload: dict[str, Any] = Field(default_factory=dict)
    # F-002/M1a：客户端操作系统与工作区根（可选；旧客户端不传时按 legacy 处理）。
    # 放在顶层便于 events 表落列，不等同于 payload 里的任意字段。
    client_os: str | None = None
    workspace_root: str | None = None
    _permit_request: bool = PrivateAttr(default=False)
    _principal: Principal | None = PrivateAttr(default=None)
    _connection_id: str | None = PrivateAttr(default=None)

    @property
    def is_reminder(self) -> bool:
        message = self.payload.get("message")
        return (self.type == EventType.MESSAGE_ADDED and isinstance(message, dict)
                and message.get("role") == "reminder")


class Operation(str, Enum):
    """文件操作类型（F-016）。

    只允许 read / write；未知值必须拒绝，不得默认 write。
    命令工具不进入文件裁决，operation 对它们无意义。
    """
    READ = "read"
    WRITE = "write"


class Verdict(str, Enum):
    """规则引擎对一次事件的判定结果。"""
    OK = "ok"                # 正常
    SUSPICIOUS = "suspicious"  # 可疑但未熔断（记录告警）
    BLOCK = "block"          # 命中熔断，应阻止 Agent 继续


class PermissionLevel(str, Enum):
    """任务路径权限级别（创新点一）。"""
    READ = "read"
    WRITE = "write"
    DENY = "deny"


class Task(BaseModel):
    """任务：一次工作目标，是权限约束的作用域。"""
    task_id: str = Field(min_length=1, description="任务唯一 ID")
    goal: str = Field(min_length=1, description="用户目标")
    work_dir: str = Field(min_length=1, description="工作目录")
    # 路径身份来源（M1a）：任务创建时登记客户端 OS，后续纯相对路径才有
    # 确定的身份前缀；不传时该任务的文件操作在严格模式下会被拒绝。
    client_os: str | None = None
    workspace_root: str | None = None


class TaskPermission(BaseModel):
    """任务的路径权限规则。"""
    task_id: str = Field(min_length=1)
    path: str = Field(min_length=1, description="路径规则，支持 * / ** 通配")
    level: PermissionLevel


class Authorization(BaseModel):
    """越权操作的追加授权记录。"""
    task_id: str = Field(min_length=1)
    path: str = Field(min_length=1)
    session_id: str | None = None
    operation: str = Field(default="write", description="被授权的操作类型 read/write")
    source: Literal["user", "agent_suggestion"]
    reason: str = Field(default="")
    confirmed: int = Field(default=0, description="是否已人工确认：user=1，agent_suggestion 待确认=0")
    confirmed_by: str | None = None
    confirmed_at: float | None = None


class SessionBinding(BaseModel):
    """会话到任务的绑定。"""
    session_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    # M1a：绑定可覆盖任务的 client_os / 工作区根（优先级高于任务）。
    principal: str | None = None
    client_os: str | None = None
    workspace_root: str | None = None
    host: str | None = None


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
    # --- 创新点一：任务权限溯源（可选，向后兼容） ---
    task_id: str | None = Field(default=None)
    default_hit: bool = False
    permission_basis: str | None = Field(default=None, description="命中的权限规则或授权依据")
    authorization_source: str | None = Field(default=None, description="若为授权放行，记录来源")
    # F-004/M5：审计记录与完整性头的版本对应关系，便于 verify 追溯。
    error_code: str | None = None
    head_stage: int | None = None
    head_version: int | None = None
    message_seq: int | None = None
    recorded_root_source: str | None = None
    principal: str | None = None
    request_id: str | None = None
    redacted: int = 0


class SessionHead(BaseModel):
    """会话完整性头（F-004 / M5）。

    `head_stage` 表示这条头是旧数据推断（0）还是正式建立（1）；
    `head_version` 每成功追加一条 admitted 消息就 +1，reconcile 不重置；
    `algo_version` 才是哈希/树算法版本，三者语义分开，避免一个字段两种含义。
    """
    session_id: str
    head_stage: int = 0
    head_version: int = 0
    message_seq: int = 0
    root_hash: str = ""
    algo_version: str = "sha256-dup-odd-v1"
    state: str = "unknown"
    trusted_root_hash: str | None = None
    reconciled_at: float | None = None
    root_version: int | None = None
    updated_at: float = 0.0


class RollbackRequest(BaseModel):
    """回滚请求：把某会话回滚到指定的可信快照。"""
    session_id: str
    snapshot_id: int


class ControlRequest(BaseModel):
    """控制请求：让某个 agent 的插件执行 pause/resume 等（CodeArts 侧 coordinate 工调用）。"""
    agent: AgentSource
    action: str = Field(description="pause | resume | deny | approve | inject | answer_approval")
    scope: str = Field(default="turn", description="turn | session")
    args: dict[str, Any] = Field(default_factory=dict)
