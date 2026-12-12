/**
 * 安全加固上报纯逻辑（T15/T16/T21/T22 的 Hook 侧载荷组装）。
 *
 * 为什么单独成文件：
 * - 这些是"把宿主观测翻译成跨端契约字段"的纯函数，无 IO、无网络、无宿主依赖；
 * - 便于用编译产物直接断言（test/security_hardening.mjs），不引入额外测试框架；
 * - 字段语义严格对齐 design_security_hardening.md 2.2.2 ⑥（只增字段、不改既有语义）。
 */
import { createHash } from 'node:crypto';

/** 消息序号的语义标记：明确这是"消息追加序号"，不是宿主的"源事件序号"。 */
export const SEQUENCE_SEMANTICS = 'message_append' as const;

/** 内容指纹（SHA-256 十六进制）。正文关闭上报时，用它向服务端证明"只报了摘要"。 */
export function digestOf(content: string): string {
  return createHash('sha256').update(content, 'utf8').digest('hex');
}

/** 文件字节指纹，带 `sha256:` 前缀（与 Hub 的 normalize_digest 口径一致，用于快照/回滚校验）。 */
export function contentDigestOfBytes(bytes: Buffer): string {
  return 'sha256:' + createHash('sha256').update(bytes).digest('hex');
}

/**
 * 规范化摘要为 `sha256:<64位小写十六进制>`：接受带或不带前缀的合法 SHA-256，其余返回 null。
 * 回滚时用它把对方给的摘要与实算摘要统一比较，避免"摘要格式不同却内容相同"的误判。
 */
export function normalizeDigest(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const match = /^(?:sha256:)?([0-9a-fA-F]{64})$/.exec(value.trim());
  return match ? 'sha256:' + match[1].toLowerCase() : null;
}

/** 回滚决策结果（纯逻辑，不含文件读写）。 */
export interface RollbackDecision {
  ok: boolean;
  result: 'success' | 'failed' | 'conflict';
  action?: 'write' | 'remove';
  contentBuf?: Buffer;
  contentDigest?: string;
  noop?: boolean;
  removed?: boolean;
  errorCode?: string;
  reason?: string;
}

/**
 * 回滚决策纯逻辑：依据"服务端下发的指令字段 + 当前文件摘要"判定能否写回。
 * 拒绝类（按安全优先级）：
 *   1) 缺 triggered_by            → E_ROLLBACK_NO_TRIGGER（零自动改动的防线）
 *   2) 路径非法/越出工作区        → E_ROLLBACK_BAD_PATH
 *   3) 当前摘要与 expect 不符     → conflict（文件已被改动）
 *   4) remove 分支                → 移除（操作前不存在）
 *   5) 缺 content / 摘要不自洽    → E_ROLLBACK_BAD_BODY / E_ROLLBACK_DIGEST_MISMATCH
 *   6) 当前已等于恢复内容         → noop（幂等，不重复写）
 *   7) 其余                       → 允许写回
 * 调用方负责：传 pathOk（是否工作区内绝对路径）、currentDigest（当前文件摘要或 null），并据 action 执行真正 IO。
 */
export function decideRollback(
  args: Record<string, unknown>, currentDigest: string | null, pathOk: boolean,
): RollbackDecision {
  if (typeof args.triggered_by !== 'string' || !args.triggered_by) {
    return { ok: false, result: 'failed', errorCode: 'E_ROLLBACK_NO_TRIGGER', reason: '缺少用户触发主体' };
  }
  if (!pathOk) {
    return { ok: false, result: 'failed', errorCode: 'E_ROLLBACK_BAD_PATH', reason: '目标路径非法或越出工作区' };
  }
  const expectCurrent = normalizeDigest(args.expect_current_digest);
  if (args.expect_current_digest != null && !expectCurrent) {
    return { ok: false, result: 'failed', errorCode: 'E_ROLLBACK_BAD_BODY', reason: '前置摘要格式无效' };
  }
  if (expectCurrent && expectCurrent !== currentDigest) {
    return { ok: false, result: 'conflict', errorCode: 'E_ROLLBACK_CONFLICT', reason: '目标文件自该操作后已被改动' };
  }
  if (args.remove === true) {
    if (currentDigest === null) {
      return { ok: true, result: 'success', action: 'remove', noop: true, removed: true };
    }
    return { ok: true, result: 'success', action: 'remove', removed: true };
  }
  if (typeof args.content !== 'string') {
    return { ok: false, result: 'failed', errorCode: 'E_ROLLBACK_BAD_BODY', reason: '缺少恢复内容' };
  }
  const contentBuf = Buffer.from(args.content, 'utf8');
  const actual = contentDigestOfBytes(contentBuf);
  const declared = normalizeDigest(args.content_digest);
  if (declared && declared !== actual) {
    return { ok: false, result: 'failed', errorCode: 'E_ROLLBACK_DIGEST_MISMATCH', reason: '恢复内容与声明摘要不符' };
  }
  if (currentDigest && currentDigest === actual) {
    return { ok: true, result: 'success', action: 'write', noop: true, contentDigest: actual };
  }
  return { ok: true, result: 'success', action: 'write', contentBuf, contentDigest: actual };
}

/**
 * 每个会话独立的消息追加序号计数器。
 * 约定：只有"新消息"才 +1，任何非消息事件（工具观测等）都不占用该序号——
 * 这正是修复 T15 中"源事件序号被当成消息序号、导致虚假 E_SEQ_GAP"的关键。
 */
export class MessageSequencer {
  private value: number;

  constructor(start = 0) {
    this.value = Number.isFinite(start) && start > 0 ? Math.trunc(start) : 0;
  }

  /** 取下一条消息的追加序号（从 1 开始）。 */
  next(): number {
    return ++this.value;
  }

  get current(): number {
    return this.value;
  }

  /** 重启后可从服务端 head.message_seq 续接（只允许往前补，不回退）。 */
  reseed(value: number): void {
    if (Number.isFinite(value) && value > this.value) this.value = Math.trunc(value);
  }
}

export interface MessagePayloadInput {
  role: string;
  content: string;
  timestamp: number;
  sequence: number;
  reportBody: boolean;
  contentDigest?: string;
  sourceSeq?: number;
}

/**
 * 构造 message_added 上报体（T15 序号语义 + T16 数据源声明）。
 * - `sequence`：消息追加序号；
 * - `sequence_semantics`：固定 "message_append"，让服务端不再拿源事件序号来判定缺口；
 * - `report_body`：正文是否上报（on/off），供服务端判"可完整重放 / 仅摘要"；
 * - `content_digest`：始终提供，正文关闭时仍可据此证明消息身份。
 */
export function buildMessagePayload(input: MessagePayloadInput): Record<string, unknown> {
  const digest = input.contentDigest ?? digestOf(input.content);
  const body = input.reportBody ? input.content : '';
  const payload: Record<string, unknown> = {
    message: { role: input.role, content: body, timestamp: input.timestamp },
    sequence: input.sequence,
    sequence_semantics: SEQUENCE_SEMANTICS,
    report_body: input.reportBody ? 'on' : 'off',
    content_digest: digest,
  };
  if (typeof input.sourceSeq === 'number' && Number.isFinite(input.sourceSeq)) {
    payload.source_seq = input.sourceSeq;
  }
  return payload;
}

export interface OperationIdInput {
  callId?: string;
  sessionId: string;
  tool: string;
  argsDigest?: string;
}

/**
 * 计算稳定的 operation_id（T21 三段关联 / T22 回滚定位）。
 * 优先用宿主 call_id；没有时用"会话 + 工具 + 参数摘要"派生，尽量让三段能对齐到同一操作。
 */
export function computeOperationId(input: OperationIdInput): string {
  if (typeof input.callId === 'string' && input.callId.trim()) return input.callId;
  return 'op_' + createHash('sha256')
    .update(JSON.stringify([input.sessionId, input.tool, input.argsDigest ?? '']))
    .digest('hex')
    .slice(0, 32);
}

export interface ToolResultInput {
  tool: string;
  operationId: string;
  callId?: string;
  ok: boolean;
  target?: string;
  error?: string;
}

/**
 * 构造 tool_result（T21 执行结果段）。
 * 红线：state 只如实反映 success/fail，**绝不伪造成功**；缺失执行结果由服务端判"结果未知/未执行"。
 */
export function buildToolResultPayload(input: ToolResultInput): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    tool: input.tool,
    ok: input.ok,
    operation_id: input.operationId,
    state: input.ok ? 'success' : 'fail',
  };
  if (input.callId) payload.call_id = input.callId;
  if (input.target) payload.target = input.target;
  if (!input.ok && input.error) payload.error = input.error;
  return payload;
}

export interface WriteSnapshotInput {
  sessionId: string;
  operationId: string;
  path: string;
  content: string;
  existed: boolean;
}

/**
 * 构造"写前快照"上报体（T22）。
 * 服务端在华为云 ECS、宿主在本机，跨网络不同机——快照由插件在写之前采集并上传，
 * 服务端保存后才能在用户点击回滚时把"操作前内容"下发回来、由插件写回。
 */
export function buildWriteSnapshot(input: WriteSnapshotInput): Record<string, unknown> {
  return {
    operation_id: input.operationId,
    path: input.path,
    content: input.content,
    content_digest: digestOf(input.content),
    existed: input.existed,
    write_intent: true,
  };
}

export interface RollbackInstruction {
  operationId: string;
  path: string;
  content: string;
  contentDigest?: string;
}

/**
 * 解析服务端下发的"回滚写回"指令。
 * 任何字段不合法都返回 null（宁可不写，也绝不盲写错误路径/内容）。
 */
export function parseRollbackInstruction(args: unknown): RollbackInstruction | null {
  if (!args || typeof args !== 'object') return null;
  const a = args as Record<string, unknown>;
  const path = typeof a.path === 'string' ? a.path : '';
  const content = typeof a.content === 'string' ? a.content : undefined;
  if (!path || content === undefined) return null;
  return {
    operationId: typeof a.operation_id === 'string' ? a.operation_id : '',
    path,
    content,
    contentDigest: typeof a.content_digest === 'string' ? a.content_digest : undefined,
  };
}
