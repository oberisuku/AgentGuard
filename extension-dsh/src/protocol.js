/**
 * AgentGuard Hub ↔ DSH 插件的线上协议定义（纯常量 + 构造函数 + 工具函数）。
 *
 * 契约来源：`docs/handoff/DSH_PLUGIN_HANDOFF.md` §5。
 * 服务端实现：`server/app/hub.py`（以 Hub 实现为准，契约变更须先记入 COLLAB_LOG）。
 *
 * 为什么单独抽一层：
 *   1. 消息字段只在这里出现一次，改动时不会漏改某个发送点；
 *   2. 纯函数便于在没有 DSH 宿主的情况下做单元/联调测试；
 *   3. 明确区分「上行（插件→Hub）」「下行（Hub→插件）」，避免两边混用。
 *
 * ⚠️ 隐私约束（§4）：payload 里敏感内容**只报摘要/哈希**，绝不上报原文。
 */

import { createHash } from 'node:crypto';

// ---------------------------------------------------------------------------
// 消息类型常量
// ---------------------------------------------------------------------------

/** 上行（插件 → Hub）。 */
export const UP = Object.freeze({
  HELLO: 'hello',
  EVENT: 'event',
  PERMIT_REQUEST: 'permit_request',
  LEASE_REQUEST: 'lease_request',
  LEASE_RELEASE: 'lease_release',
  HEARTBEAT: 'heartbeat',
  INSTRUCTION_ACK: 'instruction_ack',
});

/** 下行（Hub → 插件）。 */
export const DOWN = Object.freeze({
  HELLO_ACK: 'hello_ack',
  PERMIT_RESPONSE: 'permit_response',
  LEASE_RESULT: 'lease_result',
  INSTRUCTION: 'instruction',
});

/**
 * AgentGuard 事件类型（与服务端 `EventType` 枚举一一对应）。
 * 注意：服务端用 Pydantic 枚举校验，拼错会 422/被拒，所以这里集中定义。
 */
export const EVENT_TYPE = Object.freeze({
  MESSAGE_ADDED: 'message_added',
  FILE_EDITED: 'file_edited',
  TOOL_CALLED: 'tool_called',
  SESSION_START: 'session_start',
  SESSION_END: 'session_end',
  CONTEXT_SNAPSHOT: 'context_snapshot',
  TOOL_PRE_EXECUTE: 'tool_pre_execute',
  TOOL_RESULT: 'tool_result',
  FS_WRITE_INTENT: 'fs_write_intent',
  APPROVAL_ASKED: 'approval_asked',
  APPROVAL_DECIDED: 'approval_decided',
  AGENT_STATUS: 'agent_status',
});

/** Hub 许可决策 → DSH 侧语义（§5.3）。`ask` 表示"交人工/下一级 answerer"。 */
export const PERMIT_DECISION = Object.freeze({
  ALLOW: 'allow',
  DENY: 'deny',
  ASK: 'ask',
  CANCEL: 'cancel',
});

/** Hub 不可用时的兜底策略（来自 `hello_ack.policy`，§5.1）。 */
export const POLICY = Object.freeze({
  FAIL_OPEN: 'fail-open',
  FAIL_CLOSED: 'fail-closed',
});

/**
 * 文件读类工具名特征（用于 operation='read' 判定，与 observability.js 的 WRITE_TOOL_RE 互补）。
 * 具体词表待 DSH 实测确认。
 */
export const READ_TOOL_RE = /(read|get_file|open|cat|view|fetch|preview)/i;

// ---------------------------------------------------------------------------
// 工具函数
// ---------------------------------------------------------------------------

/**
 * 对任意值算 SHA-256 摘要，返回 `sha256:<hex>`。
 *
 * 用途：把工具参数、工具结果压成摘要再上报，满足 §4「只报摘要，不报原文」。
 * 对象先做键排序再序列化，保证同一内容摘要稳定（不同键序不算不同内容）。
 *
 * @param {unknown} value 任意可 JSON 序列化的值
 * @returns {string} `sha256:<64 hex>`
 */
export function digest(value) {
  let raw;
  try {
    raw = stableStringify(value);
  } catch {
    // 循环引用等异常值：退化为类型描述，绝不上抛打断工具调用
    raw = `[unserializable:${typeof value}]`;
  }
  return `sha256:${createHash('sha256').update(raw, 'utf8').digest('hex')}`;
}

/** 递归按 key 排序的 JSON 序列化（保证摘要稳定）。 */
function stableStringify(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value) ?? 'null';
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(',')}]`;
  const keys = Object.keys(value).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(value[k])}`).join(',')}}`;
}

/** 生成一个短随机 id（demo 用；生产可用 crypto.randomUUID()）。 */
export function shortId(prefix = 'id') {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

/**
 * 构造一个 §4 定义的 Event 对象。
 *
 * @param {object} p
 * @param {string} p.sessionId
 * @param {string} [p.agent]     默认 `dsh`
 * @param {string} p.type        `EVENT_TYPE` 之一
 * @param {Record<string, unknown>} [p.payload]
 * @returns {{session_id: string, agent: string, type: string, timestamp: number, payload: Record<string, unknown>}}
 */
export function makeEvent({ sessionId, agent = 'dsh', type, payload = {} }) {
  return {
    session_id: sessionId,
    agent,
    type,
    // Unix 秒（服务端 L1 会检查单调不减：调用方必须保证同一会话内递增）
    timestamp: Date.now() / 1000,
    payload,
  };
}
