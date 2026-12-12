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
import { randomUUID } from 'node:crypto';
import { EventEmitter } from 'node:events';

export type EventType =
  | 'message_added' | 'file_edited' | 'tool_called'
  | 'session_start' | 'session_end' | 'context_snapshot'
  | 'tool_pre_execute' | 'tool_result' | 'fs_write_intent'
  | 'approval_asked' | 'approval_decided' | 'agent_status'
  | 'rollback_result';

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
  context?: { client_os: 'windows' | 'posix'; workspace_root: string; host: string };
  onInstruction?: (ins: Instruction) => void;  // C 档：收到控制指令时回调
  reconnect?: boolean;                          // 默认启用重连
  // T16：数据源策略声明（正文是否上报），随 hello 一并声明给服务端。
  reportBody?: 'on' | 'off';
  reportBodySource?: string;
}

export class HubClient {
  private ws?: WebSocket;
  private seq = 0;
  private pending = new Map<string, (msg: Record<string, unknown>) => void>();
  private closedByUser = false;
  private retry = 0;
  private ready = false;
  private bodyAllowed = false;
  private readonly connection = new EventEmitter().setMaxListeners(0);
  private bufferedEvents: HubEvent[] = [];

  constructor(private opts: HubClientOptions) {}

  /** 建立连接。连接成功后自动发 hello 握手。 */
  connect(): void {
    if (this.closedByUser) return;
    this.ws = new WebSocket(this.opts.url);

    this.ws.on('open', () => {
      this.send({
        type: 'hello',
        agent: this.opts.agent,
        plugin_version: this.opts.pluginVersion ?? '0.1.0',
        ...this.opts.context,
        // M4：CodeArts 侧不真正暂停/恢复，control 必须如实声明 false；
        // T22：本轮已实现"回滚写回 / 写前快照"，如实声明 rollback 与 write_snapshot 能力，
        // 服务端据此决定是否下发回滚指令（未实现时不得声明 true）。
        capabilities: { observability: true, intercept: true, control: false, rollback: true, write_snapshot: true },
        // T16：数据源策略声明（正文是否上报），随 hello 一并给服务端判双端一致性。
        ...(this.opts.reportBody ? {
          report_body: this.opts.reportBody,
          data_source: { report_body: this.opts.reportBody, source: this.opts.reportBodySource ?? 'config' },
        } : {}),
        leases_supported: true,
      });
    });
    this.ws.on('message', (data) => this.onMessage(data.toString()));
    this.ws.on('close', () => {
      this.ready = false;
      this.bodyAllowed = false;
      this.connection.emit('offline');
      for (const resolve of this.pending.values()) {
        resolve({ decision: 'deny', reason: 'Hub 连接已关闭', offline: true });
      }
      this.pending.clear();
      this.maybeReconnect();
    });
    this.ws.on('error', () => { /* 错误交给 close 处理重连 */ });
  }

  private maybeReconnect(): void {
    if (this.closedByUser || this.opts.reconnect === false) return;
    // 指数退避，封顶 30s，避免 Hub 长时间不可用时疯狂重连。
    const delay = Math.min(30000, 1000 * 2 ** this.retry++);
    setTimeout(() => this.connect(), delay).unref();
  }

  private send(obj: unknown): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
    }
  }

  private onMessage(raw: string): void {
    let msg: Record<string, unknown>;
    try { msg = JSON.parse(raw); } catch { return; }
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'hello_ack' && msg.ok === true) {
      this.ready = true;
      this.bodyAllowed = msg.report_body_allowed !== false;
      this.retry = 0;
      const events = this.bufferedEvents;
      this.bufferedEvents = [];
      for (const event of events) this.event(event);
      this.connection.emit('ready');
      return;
    }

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
    if (this.ready) {
      this.send({ type: 'event', event_id: randomUUID(), event: ev });
    } else {
      if (this.bufferedEvents.length >= 128) this.bufferedEvents.shift();
      this.bufferedEvents.push(ev);
    }
  }

  /**
   * T22：回传控制指令的处理结果（instruction_ack）。
   * 回滚写回后用它把成功/失败/冲突等逐项结果告知服务端；成功回执会带上写回后的内容摘要。
   */
  instructionAck(instructionId: string, payload: Record<string, unknown>): void {
    if (!instructionId) return;
    this.send({ type: 'instruction_ack', instruction_id: instructionId, ...payload });
  }

  private waitForHandshake(timeoutMs: number): Promise<boolean> {
    if (this.ready) return Promise.resolve(true);
    if (this.closedByUser) return Promise.resolve(false);
    return new Promise((resolve) => {
      const finish = (ready: boolean) => {
        clearTimeout(timer);
        this.connection.off('ready', onReady);
        this.connection.off('offline', onOffline);
        resolve(ready);
      };
      const onReady = () => finish(true);
      const onOffline = () => finish(false);
      const timer = setTimeout(onOffline, timeoutMs);
      this.connection.once('ready', onReady);
      this.connection.once('offline', onOffline);
    });
  }

  /**
   * B 档：请求许可。**无损暂停点**——await 直到 Hub 回复。
   * @param timeoutMs 0 表示无限期（插件侧负责在动作边界挂起）。
   */
  async permit(req: {
    tool: string; path?: string; argsDigest?: string; callId?: string; operationId?: string;
    sessionId?: string; runtimeId?: string; timeoutMs?: number;
    destructive?: boolean; riskTokens?: string[]; operation?: 'read' | 'write';
    commandGuard?: boolean; inGuardList?: boolean; riskTokensVersion?: string; parsed?: boolean;
    softRiskTokens?: string[];
  }): Promise<{ decision: PermitDecision; reason: string; approvalId?: string; expiresAt?: number; offline?: boolean }> {
    const timeoutMs = req.timeoutMs ?? 8000;
    const start = Date.now();
    if (!await this.waitForHandshake(timeoutMs > 0 ? timeoutMs : 8000) || !this.ready) {
      return { decision: 'deny', reason: 'Hub 未完成握手，请检查地址、执行凭证和服务状态', offline: true };
    }
    const request_id = this.nextId('permit');
    let timer: ReturnType<typeof setTimeout> | undefined;
    const p = new Promise<Record<string, unknown>>((resolve) => {
      this.pending.set(request_id, resolve);
      if (timeoutMs > 0) timer = setTimeout(() => resolve({
        decision: 'deny', reason: 'permit timeout（fail-closed）', offline: true,
      }), Math.max(1, timeoutMs - (Date.now() - start)));
    });
    this.send({
      type: 'permit_request', request_id,
      session_id: req.sessionId ?? this.opts.sessionId, runtime_id: req.runtimeId,
      tool: req.tool, path: req.path, args_digest: req.argsDigest,
      ...(req.callId ? { call_id: req.callId } : {}),
      ...(req.operationId ? { operation_id: req.operationId } : {}),
      destructive: req.destructive, risk_tokens: req.riskTokens,
      ...(req.commandGuard !== undefined ? { command_guard: req.commandGuard ? 'on' : 'off' } : {}),
      ...(req.inGuardList !== undefined ? { in_guard_list: req.inGuardList } : {}),
      ...(req.riskTokensVersion ? { risk_tokens_version: req.riskTokensVersion } : {}),
      ...(req.parsed !== undefined ? { parsed: req.parsed } : {}),
      ...(req.softRiskTokens ? { soft_risk_tokens: req.softRiskTokens } : {}),
      timeout_ms: timeoutMs,
      ...this.opts.context,
      ...(req.operation ? { operation: req.operation } : {}),
    });
    const resp = await p;
    clearTimeout(timer);
    this.pending.delete(request_id);
    const decision = resp.decision;
    if (decision !== 'allow' && decision !== 'deny' && decision !== 'ask' && decision !== 'cancel') {
      return { decision: 'deny', reason: 'Hub 返回了无法识别的许可结果' };
    }
    // B08：当 Hub 判定为 ask 并创建了审批记录时，permit_response 可回带 approval_id / expires_at，
    // 供插件轮询审批结论（GET /approvals/{id}）。后端未提供时为 undefined，由上层走 pending 兜底。
    const approvalId = resp.approval_id !== undefined && resp.approval_id !== null
      ? String(resp.approval_id) : undefined;
    const expiresAt = typeof resp.expires_at === 'number' ? resp.expires_at : undefined;
    return { decision, reason: (resp.reason as string) ?? '', approvalId, expiresAt, offline: resp.offline === true ? true : undefined };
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

  /**
   * 订阅“连接就绪”事件（hello_ack 成功）。
   * 每次（重）连成功都会再次触发，供上层做“断线重连 / Hub 后启动后自动补绑”等幂等恢复动作。
   */
  onReady(cb: () => void): void {
    this.connection.on('ready', cb);
  }

  permitsMessageBody(): boolean {
    return this.ready && this.bodyAllowed;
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
