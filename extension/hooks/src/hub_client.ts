/**
 * Hub WebSocket 客户端（CodeArts Hook / 插件侧通用）。
 *
 * 与 server/app/hub.py 的消息契约一一对应，详见 docs/handoff/DSH_PLUGIN_HANDOFF.md §5。
 *
 * 职责：
 *  - 连接 Hub（**出站**），握手 hello / hello_ack
 *  - 上报事件 event（A 档观测）
 *  - 请求许可 permit_request → 等 permit_response（B 档无损暂停点，await 期间不占工具超时）
 *  - 申请/释放文件租约 lease_request / lease_result / lease_release（跨 Agent 互斥）
 *  - 接收控制指令 instruction（C 档）
 *  - 断线指数退避重连
 *
 * 为什么用 WS 出站而不是让 Hub 主动连我们：见交接文档 §3（无需对端开入站、可自建鉴权）。
 */
import WebSocket from 'ws';

export type EventType =
  | 'message_added' | 'file_edited' | 'tool_called'
  | 'session_start' | 'session_end' | 'context_snapshot'
  | 'tool_pre_execute' | 'tool_result' | 'fs_write_intent'
  | 'approval_asked' | 'approval_decided' | 'agent_status';

export type AgentSource = 'codearts' | 'dsh' | 'codex' | 'unknown';

export interface HubEvent {
  session_id: string;
  agent: AgentSource;
  type: EventType;
  timestamp: number;
  payload: Record<string, unknown>;
}

export type PermitDecision = 'allow' | 'deny' | 'ask' | 'cancel';

export interface Instruction {
  type: 'instruction';
  instruction_id: string;
  action: string;   // pause | resume | deny | approve | inject | answer_approval
  scope: string;    // turn | session
  args: Record<string, unknown>;
}

export interface HubClientOptions {
  url: string;            // 形如 ws://127.0.0.1:8080/ws/agent?token=...
  agent: AgentSource;
  sessionId: string;
  pluginVersion?: string;
  onInstruction?: (ins: Instruction) => void;  // C 档：收到控制指令时回调
  reconnect?: boolean;                          // 默认启用重连
}

export class HubClient {
  private ws?: WebSocket;
  private seq = 0;
  private pending = new Map<string, (msg: Record<string, unknown>) => void>();
  private closedByUser = false;
  private retry = 0;

  constructor(private opts: HubClientOptions) {}

  /** 建立连接。连接成功后自动发 hello 握手。 */
  connect(): void {
    this.ws = new WebSocket(this.opts.url);

    this.ws.on('open', () => {
      this.retry = 0;
      this.send({
        type: 'hello',
        agent: this.opts.agent,
        plugin_version: this.opts.pluginVersion ?? '0.1.0',
        capabilities: { observability: true, intercept: true, control: true },
        leases_supported: true,
      });
    });
    this.ws.on('message', (data) => this.onMessage(data.toString()));
    this.ws.on('close', () => this.maybeReconnect());
    this.ws.on('error', () => { /* 错误交给 close 处理重连 */ });
  }

  private maybeReconnect(): void {
    if (this.closedByUser || this.opts.reconnect === false) return;
    // 指数退避，封顶 30s，避免 Hub 长时间不可用时疯狂重连。
    const delay = Math.min(30000, 1000 * 2 ** this.retry++);
    setTimeout(() => this.connect(), delay);
  }

  private send(obj: unknown): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
    }
  }

  private onMessage(raw: string): void {
    let msg: Record<string, unknown>;
    try { msg = JSON.parse(raw); } catch { return; }

    // permit_response / lease_result 通过请求 id 回到对应的 await
    const key = (msg.request_id ?? msg.lease_id) as string | undefined;
    if ((msg.type === 'permit_response' || msg.type === 'lease_result') && key) {
      const resolver = this.pending.get(key);
      if (resolver) { this.pending.delete(key); resolver(msg); }
      return;
    }
    if (msg.type === 'instruction') {
      this.opts.onInstruction?.(msg as unknown as Instruction);
      return;
    }
    // hello_ack / instruction_ack：当前无需处理
  }

  /** A 档：上报一个事件。 */
  event(ev: HubEvent): void {
    this.send({ type: 'event', event: ev });
  }

  /**
   * B 档：请求许可。**无损暂停点**——await 直到 Hub 回复。
   * @param timeoutMs 0 表示无限期（插件侧负责在动作边界挂起）。
   */
  async permit(req: {
    tool: string; path?: string; argsDigest?: string; sessionId?: string; timeoutMs?: number;
    destructive?: boolean; riskTokens?: string[]; operation?: 'read' | 'write';
  }): Promise<{ decision: PermitDecision; reason: string }> {
    const request_id = this.nextId('permit');
    const p = new Promise<Record<string, unknown>>((resolve) => this.pending.set(request_id, resolve));
    // 超时兜底：Hub 不可达/无响应时默认阻断（fail-closed），避免静默放行。
    const timeoutMs = req.timeoutMs ?? 0;
    if (timeoutMs > 0) {
      setTimeout(() => {
        const resolver = this.pending.get(request_id);
        if (resolver) {
          this.pending.delete(request_id);
          resolver({ decision: 'deny', reason: 'permit timeout（fail-closed）' });
        }
      }, timeoutMs);
    }
    this.send({
      type: 'permit_request', request_id,
      session_id: req.sessionId ?? this.opts.sessionId,
      tool: req.tool, path: req.path, args_digest: req.argsDigest,
      destructive: req.destructive, risk_tokens: req.riskTokens,
      timeout_ms: req.timeoutMs ?? 0,
      ...(req.operation ? { operation: req.operation } : {}),
    });
    const resp = await p;
    return { decision: resp.decision as PermitDecision, reason: (resp.reason as string) ?? '' };
  }

  /** 申请文件租约（写操作前调用）。 */
  async lease(path: string, mode: 'read' | 'write', ttlMs = 30000): Promise<{ granted: boolean; expiresAt: number }> {
    const lease_id = this.nextId('lease');
    const p = new Promise<Record<string, unknown>>((resolve) => this.pending.set(lease_id, resolve));
    this.send({ type: 'lease_request', lease_id, session_id: this.opts.sessionId, path, mode, ttl_ms: ttlMs });
    const resp = await p;
    return { granted: resp.granted as boolean, expiresAt: resp.expires_at as number };
  }

  /** 释放文件租约。 */
  releaseLease(path: string): void {
    this.send({ type: 'lease_release', lease_id: '', session_id: this.opts.sessionId, path });
  }

  /** 主动关闭（不再自动重连）。 */
  close(): void {
    this.closedByUser = true;
    this.ws?.close();
  }

  private nextId(prefix: string): string {
    return `${prefix}-${Date.now()}-${this.seq++}`;
  }
}