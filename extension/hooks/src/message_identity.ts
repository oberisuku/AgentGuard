/**
 * 消息身份与客户端去重（F-007 / T-305）。
 *
 * 问题：`experimental.chat.messages.transform` 每次会把**整段历史**交回来，
 * 如果直接逐条上报，同一条消息会被反复追加，Merkle 树越滚越大，
 * 服务端看到的“上下文”也不再等于宿主的真实上下文。
 *
 * 做法：
 * - 优先用宿主给的消息 id（`info.id` / `message.id`）；
 * - 没有 id 时用 `role + content + 消息自身时间戳` 生成稳定摘要；
 * - 用有界 LRU 记录已发送身份，只发“没见过”的消息；
 * - 时间戳缺失才用当前时间，避免每次 transform 都生成新身份。
 */
import { createHash } from 'node:crypto';

export const DEFAULT_DEDUP_CAPACITY = 1024;

export function messageIdOf(role: string, content: string, timestamp: number): string {
  const raw = `${role}|${content}|${timestamp}`;
  return `m_${createHash('sha256').update(raw).digest('hex').slice(0, 32)}`;
}

/** 有界 LRU：只用于“是否已发送”，不持久化；进程重启后重新计数。 */
export class MessageDeduper {
  private readonly seen = new Map<string, true>();
  private readonly capacity: number;

  constructor(capacity: number = DEFAULT_DEDUP_CAPACITY) {
    this.capacity = Math.max(1, capacity);
  }

  /** 返回 true 表示第一次见到（应该发送）；false 表示重复（跳过）。 */
  shouldSend(id: string): boolean {
    if (!id) return false;
    if (this.seen.has(id)) return false;
    this.seen.set(id, true);
    if (this.seen.size > this.capacity) {
      const oldest = this.seen.keys().next().value as string | undefined;
      if (oldest) this.seen.delete(oldest);
    }
    return true;
  }

  get size(): number {
    return this.seen.size;
  }
}

/** 从消息对象取稳定身份：宿主 id 优先，否则摘要。 */
export function identityOf(
  message: { id?: unknown; role?: unknown; content?: unknown; timestamp?: unknown },
  fallbackTimestamp: number,
): string {
  if (typeof message.id === 'string' && message.id.length > 0) return message.id;
  const role = typeof message.role === 'string' ? message.role : 'assistant';
  const content = typeof message.content === 'string' ? message.content : '';
  const timestamp = typeof message.timestamp === 'number'
    ? message.timestamp
    : fallbackTimestamp;
  return messageIdOf(role, content, timestamp);
}