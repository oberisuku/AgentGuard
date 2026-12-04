/**
 * Hub 客户端：DSH 插件与 AgentGuard Hub 之间的 WebSocket 长连接。
 *
 * 职责（只做传输，不碰 DSH 业务语义）：
 *   - 出站连接 + `hello` 握手（`hello_ack` 拿到 `policy`/`hub_version`）
 *   - 断线指数退避重连（带抖动），重连成功后重新握手
 *   - 心跳（既保活，也让 Hub 续约本会话持有的文件租约，见 §5.4）
 *   - 事件上报 `event`（未连接时进有界缓冲，超限丢最旧并计数）
 *   - 请求/响应配对：`permit_request→permit_response`、`lease_request→lease_result`
 *   - 接收 `instruction` 并回执 `instruction_ack`（真正的 pause/resume 在 C 档实现）
 *
 * 为什么不用 DSH 的 `ctx.webServer.register` 做入站：那个 server 默认无鉴权，
 * 出站连接由 Hub 校验 token 更安全（§3 的关键决策）。
 *
 * 为什么连接失败不抛错：插件在 DSH 进程里跑，Hub 挂掉不应拖垮 Agent。
 * 断线期间按 `policy` 兜底（demo 默认 fail-open），危险工具的本地 fail-closed 由上层决定。
 */

import { DOWN, POLICY, UP, digest, shortId } from './protocol.js';

/** 默认能力声明（写进 hello，便于 Hub 侧按能力下发指令）。 */
const DEFAULT_CAPABILITIES = Object.freeze({
  observability: true,
  // B 档（许可转发）已接通：声明 true，Hub 会按 intercept 能力走许可请求
  intercept: true,
  // C 档（pause/resume 无损暂停）在阶段 3 打开
  control: false,
});

/** 请求类消息的默认超时（8s，与 CodeArts 侧对齐；超时按 fail-closed 阻断）。 */
const REQUEST_TIMEOUT_MS = 8000;

export class HubClient {
  /**
   * @param {object} opts
   * @param {string} opts.hubUrl          形如 `ws://127.0.0.1:8080/ws/agent`
   * @param {string} opts.token           鉴权 token（Hub 校验 query 参数）
   * @param {string} [opts.agentName]     hello 里的 agent 名，默认 `dsh`
   * @param {string} [opts.pluginVersion]
   * @param {number} [opts.heartbeatMs]
   * @param {number} [opts.reconnectMinMs]
   * @param {number} [opts.reconnectMaxMs]
   * @param {number} [opts.maxBuffer]     未连接时事件缓冲上限
   * @param {(level: string, msg: string) => void} [opts.logger]
   * @param {(instruction: object) => Promise<boolean>|boolean} [opts.onInstruction]
   *        C 档入口：返回 true 表示已执行（会 ack ok:true），false/抛错 → ack ok:false
   */
  constructor(opts) {
    if (!opts || typeof opts.hubUrl !== 'string' || !opts.hubUrl) {
      throw new TypeError('HubClient: hubUrl 必填');
    }
    this.hubUrl = opts.hubUrl;
    this.token = opts.token ?? '';
    this.agentName = opts.agentName ?? 'dsh';
    this.pluginVersion = opts.pluginVersion ?? '0.1.0';
    this.heartbeatMs = opts.heartbeatMs ?? 10_000;
    this.reconnectMinMs = opts.reconnectMinMs ?? 1_000;
    this.reconnectMaxMs = opts.reconnectMaxMs ?? 30_000;
    this.maxBuffer = opts.maxBuffer ?? 500;
    this.capabilities = { ...DEFAULT_CAPABILITIES, ...(opts.capabilities ?? {}) };
    this.onInstruction = opts.onInstruction;
    this.log = opts.logger ?? (() => {});

    /** @type {WebSocket | null} */
    this.ws = null;
    this.ready = false;
    /** @type {string} Hub 声明的兜底策略（默认 fail-closed，握手后以服务端下发为准） */
    this.policy = POLICY.FAIL_CLOSED;
    this.hubVersion = null;
    /** @type {Set<string>} 已登记会话 id（心跳按会话续约租约） */
    this.sessions = new Set();
    /** @type {object[]} 未连接时的事件缓冲 */
    this.buffer = [];
    this.dropped = 0;
    /** @type {Map<string, {resolve: (v: any) => void, reject: (e: Error) => void, timer: any}>} */
    this.pending = new Map();

    this._started = false;
    this._stopping = false;
    this._attempt = 0;
    this._reconnectTimer = null;
    this._heartbeatTimer = null;
    /** @type {Record<string, Set<Function>>} 极简事件发射器 */
    this._listeners = Object.create(null);
  }

  // -------------------------------------------------------------------------
  // 生命周期
  // -------------------------------------------------------------------------

  /** 启动连接循环（幂等）。 */
  start() {
    if (this._started) return;
    this._started = true;
    this._stopping = false;
    this._connect();
  }

  /** 停止：断连、清定时器、拒绝未完成请求。 */
  stop() {
    this._stopping = true;
    this._started = false;
    if (this._reconnectTimer) clearTimeout(this._reconnectTimer);
    if (this._heartbeatTimer) clearInterval(this._heartbeatTimer);
    this._reconnectTimer = null;
    this._heartbeatTimer = null;
    this._failPending('hub client stopped');
    try {
      this.ws?.close();
    } catch {
      /* 忽略关闭期异常 */
    }
    this.ws = null;
    this.ready = false;
  }

  /** 是否已握手完成（可以无缓冲地直接发事件）。 */
  get connected() {
    return this.ready;
  }

  /** 登记一个会话：心跳会为每个登记会话续约 Hub 侧文件租约。 */
  registerSession(sessionId) {
    if (sessionId) this.sessions.add(sessionId);
  }

  /** 注销会话（agent 被销毁时调用）。 */
  unregisterSession(sessionId) {
    this.sessions.delete(sessionId);
  }

  // -------------------------------------------------------------------------
  // 事件订阅（插件内部用；不暴露给 DSH）
  // -------------------------------------------------------------------------

  on(event, fn) {
    (this._listeners[event] ??= new Set()).add(fn);
    return () => this.off(event, fn);
  }

  off(event, fn) {
    this._listeners[event]?.delete(fn);
  }

  _emit(event, payload) {
    const set = this._listeners[event];
    if (!set) return;
    for (const fn of [...set]) {
      try {
        fn(payload);
      } catch (err) {
        this.log('warn', `[hub] 监听器 ${event} 抛错：${String(err)}`);
      }
    }
  }

  // -------------------------------------------------------------------------
  // 连接与握手
  // -------------------------------------------------------------------------

  _url() {
    const sep = this.hubUrl.includes('?') ? '&' : '?';
    return `${this.hubUrl}${sep}token=${encodeURIComponent(this.token)}`;
  }

  _connect() {
    if (this._stopping) return;
    const Ctor = globalThis.WebSocket;
    if (typeof Ctor !== 'function') {
      // Node < 22 没有内置 WS 客户端；明确报错，避免静默不工作
      this.log('error', '[hub] 当前运行时没有全局 WebSocket（需要 Node >= 22）');
      this._emit('fatal', new Error('no global WebSocket'));
      return;
    }
    this.log('info', `[hub] 连接 ${this.hubUrl}（第 ${this._attempt + 1} 次尝试）`);
    let ws;
    try {
      ws = new Ctor(this._url());
    } catch (err) {
      this.log('error', `[hub] 创建 WebSocket 失败：${String(err)}`);
      this._scheduleReconnect();
      return;
    }
    this.ws = ws;

    ws.addEventListener('open', () => {
      this.log('info', '[hub] TCP 已连上，发送 hello');
      this._sendRaw({
        type: UP.HELLO,
        agent: this.agentName,
        plugin_version: this.pluginVersion,
        capabilities: this.capabilities,
        leases_supported: true,
      });
    });

    ws.addEventListener('message', (ev) => {
      this._handleMessage(ev.data);
    });

    ws.addEventListener('error', (ev) => {
      // 期间的具体错误信息不可靠（undici 只给通用事件）；重连逻辑统一在 close 里
      this.log('warn', `[hub] WebSocket 错误：${ev?.message ?? 'unknown'}`);
    });

    ws.addEventListener('close', (ev) => {
      const wasReady = this.ready;
      this.ready = false;
      this.ws = null;
      if (this._heartbeatTimer) clearInterval(this._heartbeatTimer);
      this._heartbeatTimer = null;
      this._failPending(`hub 连接断开（code=${ev?.code ?? '?'}）`);
      this._emit('close', { code: ev?.code, wasReady });
      if (this._stopping) return;
      // 4401 = token 校验失败：这是配置问题，不该高频重试
      if (ev?.code === 4401) {
        this.log('error', '[hub] 认证失败（4401）：请检查 token 配置，退避重试');
        this._attempt = Math.max(this._attempt, 5);
      }
      this._scheduleReconnect();
    });
  }

  _scheduleReconnect() {
    if (this._stopping || this._reconnectTimer) return;
    const base = Math.min(
      this.reconnectMaxMs,
      this.reconnectMinMs * 2 ** Math.min(this._attempt, 10),
    );
    // ±20% 抖动：多插件同时重连时避免同步风暴
    const delay = Math.round(base * (0.8 + Math.random() * 0.4));
    this._attempt += 1;
    this.log('info', `[hub] ${delay}ms 后重连`);
    this._reconnectTimer = setTimeout(() => {
      this._reconnectTimer = null;
      this._connect();
    }, delay);
    this._reconnectTimer.unref?.();
  }

  _startHeartbeat() {
    if (this._heartbeatTimer) clearInterval(this._heartbeatTimer);
    this._heartbeatTimer = setInterval(() => {
      // 每个登记会话发一条：Hub 用 session_id 定位 owner 并续约（§5.4）
      const ids = this.sessions.size > 0 ? [...this.sessions] : [this.agentName];
      for (const sessionId of ids) {
        this._sendRaw({ type: UP.HEARTBEAT, ts: Date.now() / 1000, session_id: sessionId });
      }
    }, this.heartbeatMs);
    this._heartbeatTimer.unref?.();
  }

  // -------------------------------------------------------------------------
  // 收消息
  // -------------------------------------------------------------------------

  _handleMessage(data) {
    let msg;
    try {
      msg = JSON.parse(typeof data === 'string' ? data : String(data));
    } catch {
      this.log('warn', '[hub] 收到非 JSON 帧，忽略');
      return;
    }
    switch (msg?.type) {
      case DOWN.HELLO_ACK: {
        this.ready = true;
        this._attempt = 0;
        this.hubVersion = msg.hub_version ?? null;
        this.policy = msg.policy === POLICY.FAIL_CLOSED ? POLICY.FAIL_CLOSED : POLICY.FAIL_OPEN;
        this.log('info', `[hub] 握手成功（hub=${this.hubVersion}，policy=${this.policy}）`);
        this._startHeartbeat();
        this._flushBuffer();
        this._emit('ready', { hubVersion: this.hubVersion, policy: this.policy });
        break;
      }
      case DOWN.PERMIT_RESPONSE:
        this._settle(msg.request_id, {
          decision: msg.decision ?? 'ask',
          reason: msg.reason ?? '',
        });
        break;
      case DOWN.LEASE_RESULT:
        this._settle(msg.lease_id, {
          granted: Boolean(msg.granted),
          mode: msg.mode ?? 'write',
          expiresAt: msg.expires_at ?? null,
        });
        break;
      case DOWN.INSTRUCTION:
        void this._handleInstruction(msg);
        break;
      default:
        this.log('warn', `[hub] 未知下行消息 type=${String(msg?.type)}，忽略`);
    }
  }

  /**
   * 处理 Hub 下发的控制指令（C 档）。
   *
   * 阶段 1 只做**如实回执**：没有实现的动作回 `ok:false` + 原因，
   * 而不是假装成功——否则 Hub 侧与答辩口径都会高估能力（§5.5/§7）。
   */
  async _handleInstruction(instr) {
    let ok = false;
    let reason = 'control 档未实现（阶段 3）';
    if (typeof this.onInstruction === 'function') {
      try {
        ok = await this.onInstruction(instr);
        if (ok) reason = 'executed';
      } catch (err) {
        reason = `执行失败：${String(err)}`;
      }
    }
    this._sendRaw({
      type: UP.INSTRUCTION_ACK,
      instruction_id: instr?.instruction_id,
      ok,
      reason,
    });
    this._emit('instruction', { instruction: instr, ok, reason });
  }

  // -------------------------------------------------------------------------
  // 发消息
  // -------------------------------------------------------------------------

  _sendRaw(obj) {
    const ws = this.ws;
    if (!ws || ws.readyState !== 1 /* OPEN */) return false;
    try {
      ws.send(JSON.stringify(obj));
      return true;
    } catch (err) {
      this.log('warn', `[hub] 发送失败：${String(err)}`);
      return false;
    }
  }

  /** 未连接时的有界缓冲（丢最旧，保留最新，避免内存无限增长）。 */
  _flushBuffer() {
    if (this.buffer.length === 0) return;
    const pending = this.buffer;
    this.buffer = [];
    for (const msg of pending) this._sendRaw(msg);
    if (this.dropped > 0) {
      this.log('warn', `[hub] 断线期间丢弃了 ${this.dropped} 条事件（缓冲上限 ${this.maxBuffer}）`);
      this.dropped = 0;
    }
  }

  /**
   * 上报一个 §4 事件（A 档主通道）。
   * @param {object} event makeEvent() 产出的对象
   * @returns {boolean} 是否已直接发出（false = 进了缓冲）
   */
  sendEvent(event) {
    const msg = { type: UP.EVENT, event };
    if (this.ready && this._sendRaw(msg)) return true;
    if (this.buffer.length >= this.maxBuffer) {
      this.buffer.shift();
      this.dropped += 1;
    }
    this.buffer.push(msg);
    return false;
  }

  /**
   * B 档：请求一次工具执行许可。
   * @param {object} req
   * @param {string} req.sessionId
   * @param {string} req.tool
   * @param {unknown} [req.args]      只用来算摘要，原文不出本机
   * @param {string} [req.path]
   * @param {'read'|'write'} [req.operation] 受支持的文件读写操作；缺省不补写（命令类工具）
   * @param {number} [req.timeoutMs]  0 = 无限期（无损暂停）
   * @param {AbortSignal} [req.signal] 用户 stop / 回合取消时中止等待
   * @returns {Promise<{decision: string, reason: string}>}
   */
  requestPermit(req) {
    return this._request({
      idField: 'request_id',
      build: (id) => ({
        type: UP.PERMIT_REQUEST,
        request_id: id,
        session_id: req.sessionId,
        tool: req.tool,
        args_digest: digest(req.args ?? null),
        ...(req.path ? { path: req.path } : {}),
        ...(req.operation ? { operation: req.operation } : {}),
        timeout_ms: req.timeoutMs ?? REQUEST_TIMEOUT_MS,
      }),
      signal: req.signal,
      what: 'permit',
    });
  }

  /**
   * C 档：申请文件租约（写操作前必须调用，§5.4）。
   * @returns {Promise<{granted: boolean, mode: string, expiresAt: number|null}>}
   */
  requestLease(req) {
    return this._request({
      idField: 'lease_id',
      build: (id) => ({
        type: UP.LEASE_REQUEST,
        lease_id: id,
        session_id: req.sessionId,
        path: req.path,
        mode: req.mode ?? 'write',
        ttl_ms: req.ttlMs ?? 30_000,
      }),
      signal: req.signal,
      what: 'lease',
    });
  }

  /** 释放文件租约。 */
  releaseLease({ sessionId, path }) {
    this._sendRaw({ type: UP.LEASE_RELEASE, session_id: sessionId, path });
  }

  /**
   * 统一「发请求 + 等同 id 响应」。
   * 未连接时立即拒绝（带 `code`），由上层按 policy 决定放行/拒绝，避免永久挂起。
   */
  _request({ idField, build, signal, what }) {
    if (!this.ready) {
      const err = new Error(`hub 未连接，无法发起 ${what} 请求`);
      err.code = 'HUB_OFFLINE';
      return Promise.reject(err);
    }
    if (signal?.aborted) {
      const err = new Error(`${what} 请求已被取消`);
      err.code = 'ABORTED';
      return Promise.reject(err);
    }
    const id = shortId(what);
    const msg = build(id);
    return new Promise((resolve, reject) => {
      const onAbort = () => {
        this._cleanupPending(id);
        const err = new Error(`${what} 请求被中止（signal）`);
        err.code = 'ABORTED';
        reject(err);
      };
      const timer = REQUEST_TIMEOUT_MS
        ? setTimeout(() => {
            this._cleanupPending(id);
            const err = new Error(`${what} 请求超时`);
            err.code = 'TIMEOUT';
            reject(err);
          }, REQUEST_TIMEOUT_MS)
        : null;
      this.pending.set(id, { resolve, reject, timer, signal, onAbort });
      signal?.addEventListener?.('abort', onAbort, { once: true });
      if (!this._sendRaw(msg)) {
        this._cleanupPending(id);
        const err = new Error(`hub 未连接，${what} 请求发送失败`);
        err.code = 'HUB_OFFLINE';
        reject(err);
      }
    });
  }

  _cleanupPending(id) {
    const entry = this.pending.get(id);
    if (!entry) return;
    if (entry.timer) clearTimeout(entry.timer);
    entry.signal?.removeEventListener?.('abort', entry.onAbort);
    this.pending.delete(id);
  }

  _settle(id, value) {
    if (!id) return;
    const entry = this.pending.get(id);
    if (!entry) {
      this.log('warn', `[hub] 收到未知 id 的响应：${id}`);
      return;
    }
    this._cleanupPending(id);
    entry.resolve(value);
  }

  _failPending(reason) {
    for (const [id, entry] of [...this.pending]) {
      this._cleanupPending(id);
      const err = new Error(reason);
      err.code = 'HUB_DISCONNECTED';
      entry.reject(err);
    }
  }
}
