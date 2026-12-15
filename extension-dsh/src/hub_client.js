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

import { DOWN, POLICY, UP, digest, normalizeClientOs, shortId } from './protocol.js';
import { readVerificationFile, ResourceIdentity } from './resource_identity.js';

/** 默认能力声明（写进 hello，便于 Hub 侧按能力下发指令）。 */
const DEFAULT_CAPABILITIES = Object.freeze({
  observability: true,
  // B 档（许可转发）已接通：声明 true，Hub 会按 intercept 能力走许可请求
  intercept: true,
  // C 档（pause/resume 无损暂停）在阶段 3 打开
  control: false,
  // T22：写前快照采集/上传能力（Hub 据此判断该端能否参与跨机回滚）
  write_snapshot: true,
  // T22：回滚写回能力（Hub 下发 rollback* 指令前可据此门控，避免"假发送"）
  rollback: true,
});

/** 请求类消息的默认超时（8s）；`timeout_ms=0` 表示无限期，不再套这个值（F-019）。 */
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
   * @param {'windows'|'posix'} [opts.clientOs]     真实宿主平台（§5.1，缺省按 process.platform 推断）
   * @param {string} [opts.workspaceRoot] 本次工作区根（§5.1，缺省空串则不上报，由服务端判断）
   * @param {string} [opts.host]          宿主标识（§5.1）
   * @param {number} [opts.permitTimeoutMs] 许可请求缺省超时（F-019：仅用于缺省，0 表示无限期）
   * @param {'on'|'off'} [opts.reportBody] T16 数据源声明：本端是否上报消息正文（写进 hello）
   * @param {string} [opts.reportBodySource] 该声明的来源（config/default，便于审计区分）
   * @param {(level: string, msg: string) => void} [opts.logger]
   * @param {(instruction: object) => Promise<boolean|object>|boolean|object} [opts.onInstruction]
   *        下行指令入口：返回 true / `{ok:true,...}` 表示已执行（会 ack ok:true 并带上明细），
   *        false / `{ok:false,...}` → ack ok:false；**返回 `undefined` 表示不认领该指令**
   *        （回执按"能力不支持"如实说明，绝不假装成功）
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
    // D-01：路径上下文身份。值必须来自真实宿主/配置，不得写死 posix。
    this.clientOs = normalizeClientOs(opts.clientOs);
    this.workspaceRoot = String(opts.workspaceRoot ?? '');
    this.host = String(opts.host ?? '');
    // D-05：许可缺省超时（单次请求可覆盖）
    this.permitTimeoutMs = Number.isFinite(opts.permitTimeoutMs)
      ? Number(opts.permitTimeoutMs)
      : REQUEST_TIMEOUT_MS;
    this.capabilities = { ...DEFAULT_CAPABILITIES, evidence_read: true, ...(opts.capabilities ?? {}) };
    // T16：数据源策略声明值必须如实（不发正文就声明 off），随 hello 上报，服务端
    // 据此区分"没有消息"与"客户端选择不上报正文"，避免空数据被误判为可完整验证。
    this.reportBody = opts.reportBody === 'on' || opts.reportBody === 'off' ? opts.reportBody : 'off';
    this.reportBodySource = String(opts.reportBodySource ?? 'default');
    this.onInstruction = opts.onInstruction;
    /** @type {object|null} 最近一条下行指令及其回执明细（排障/自测用） */
    this.lastInstruction = null;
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
    /**
     * D-04：已获得的租约（服务端生成的 lease_id → 租约详情）。
     * 注意：`lease_result` 里回的是**服务端生成**的 `lease_id`，不是我们请求里的 id，
     * 因此租约请求按 FIFO 配对（同一连接同一时刻只允许一个在途租约请求）。
     * @type {Map<string, {path?: string, mode?: string, expiresAt?: number, resourceIdentity?: string}>}
     */
    this.leases = new Map();
    this.identities = new ResourceIdentity();
    this.resourceProbes = new Map();
    this.resourceIdentityEnabled = false;
    /** @type {Array<{resolve: Function, reject: Function, timer: any}>} 在途租约请求队列（FIFO） */
    this._leaseWaiters = [];

    this._started = false;
    this._stopping = false;
    this._handshake = null;
    this._unavailable = '';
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
    this._unavailable = '';
    this._started = true;
    this._stopping = false;
    this._connect();
  }

  /** 停止：断连、清定时器、拒绝未完成请求。 */
  stop() {
    this.leases.clear();
    this.resourceProbes.clear();
    this._stopping = true;
    this._started = false;
    clearTimeout(this._handshake);
    this._emit('unavailable', 'DSH 守卫已停止');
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

  // Gate only unsent operations. Never replay a permit, lease or validation.
  waitForReady(signal, budget = 8000) {
    return new Promise((resolve, reject) => {
      const done = reason => {
        clearTimeout(timer);
        offReady();
        offStop();
        signal?.removeEventListener('abort', cancel);
        if (!reason) return resolve();
        reject(Object.assign(new Error(reason), { code: signal?.aborted ? 'ABORTED' : 'HUB_OFFLINE' }));
      };
      const cancel = () => done('操作已取消');
      const offReady = this.on('ready', () => done());
      const offStop = this.on('unavailable', done);
      const timer = setTimeout(() => done('Hub 握手超时。请核对网络，完全退出 DSH 后用 AgentGuard.cmd 选 2 启动当前双端项目。'),
        Math.min(8000, budget > 0 ? budget : 8000));
      signal?.addEventListener('abort', cancel, {once:true});
      if (signal?.aborted) cancel();
      else if (this.ready) done();
      else if (!this._started || this._unavailable) done(this._unavailable || 'Hub 未启动');
    });
  }

  async _remainingBudget(signal, timeoutMs) {
    const start = Date.now();
    await this.waitForReady(signal, timeoutMs);
    if (!timeoutMs) return 0;
    const remaining = timeoutMs - Math.max(0, Date.now() - start);
    if (remaining <= 0) throw Object.assign(new Error('等待 Hub 超时'), { code:'TIMEOUT' });
    return remaining;
  }

  _connect() {
    if (this._stopping) return;
    const Ctor = globalThis.WebSocket;
    if (typeof Ctor !== 'function') {
      // Node < 22 没有内置 WS 客户端；明确报错，避免静默不工作
      this.log('error', '[hub] 当前运行时没有全局 WebSocket（需要 Node >= 22）');
      this._unavailable = 'DSH 运行环境缺少 WebSocket，请更新 DSH';
      this._emit('unavailable', this._unavailable);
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
    const retire = ev => {
      if (this.ws !== ws) return;
      clearTimeout(this._handshake);
      this.ws = null;
      this.ready = false;
      this.leases.clear();
      this.resourceProbes.clear();
      clearInterval(this._heartbeatTimer);
      this._heartbeatTimer = null;
      this._failPending('hub 连接断开');
      if ([4401,4403].includes(ev?.code)) {
        this._unavailable = '空间连接被拒绝，请用助手选 4 检查当前项目接入配置';
        this._emit('unavailable', this._unavailable);
        this._attempt = Math.max(this._attempt, 5);
      }
      this._emit('close', {code:ev?.code, wasReady:ev?.wasReady});
      this._scheduleReconnect();
    };
    const drop = () => {
      if (this.ws !== ws) return;
      retire({wasReady:this.ready});
      try { ws.close(); } catch {}
    };
    this._handshake = setTimeout(drop, 5000);
    this._handshake.unref?.();

    ws.addEventListener('open', () => {
      if (this.ws !== ws) return;
      this.log('info', '[hub] TCP 已连上，发送 hello');
      this._sendRaw({
        type: UP.HELLO,
        agent: this.agentName,
        plugin_version: this.pluginVersion,
        capabilities: this.capabilities,
        // D-01：路径裁决的身份来源，必须如实（缺失时服务端 fail-closed）
        client_os: this.clientOs,
        ...(this.workspaceRoot ? { workspace_root: this.workspaceRoot } : {}),
        ...(this.host ? { host: this.host } : {}),
        // T16：数据源策略声明（report_body=on/off；source 说明来源）
        report_body: this.reportBody,
        data_source: { report_body: this.reportBody, source: this.reportBodySource },
        leases_supported: true,
      });
    });

    ws.addEventListener('message', (ev) => {
      if (this.ws === ws) this._handleMessage(ev.data);
    });

    // Some hosts never deliver close after a failed handshake.
    ws.addEventListener('error', () => {
      if (this.ws !== ws) return;
      clearTimeout(this._handshake);
      this._handshake = setTimeout(drop, 100);
    });
    ws.addEventListener('close', ev => retire({code:ev.code, wasReady:this.ready}));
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
      const active = [...this.leases].filter(([, info]) => info.perCall).map(([id]) => id);
      if (active.length) this._sendRaw({ type: UP.HEARTBEAT, lease_ids: active });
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
        if (this.ready) return;
        clearTimeout(this._handshake);
        this._unavailable = '';
        this.ready = true;
        this.messageBodyAllowed = msg.report_body_allowed !== false;
        this._attempt = 0;
        this.hubVersion = msg.hub_version ?? null;
        this.resourceIdentityEnabled = msg.resource_identity_supported === true;
        this.policy = msg.policy === POLICY.FAIL_CLOSED ? POLICY.FAIL_CLOSED : POLICY.FAIL_OPEN;
        this.log('info', `[hub] 握手成功（hub=${this.hubVersion}，policy=${this.policy}）`);
        this._startHeartbeat();
        this._flushBuffer();
        this._emit('ready', { hubVersion: this.hubVersion, policy: this.policy });
        break;
      }
      case DOWN.PERMIT_RESPONSE:
        // B07：B05 审批状态机就绪后，Hub 可在 ask 的许可响应里回 `approval_id`
        // （design.md §2.1.3(b)）。这里只做**透传**：插件据此轮询 `GET /approvals/{id}`，
        // 缺省时仍走既有授权行轮询，向后兼容。
        this._settle(msg.request_id, {
          decision: msg.decision ?? 'ask',
          reason: msg.reason ?? '',
          errorCode: msg.error_code ?? null,
          approvalId: msg.approval_id ?? msg.approvalId ?? null,
          approvalPath: msg.approval_path ?? null,
          expiresAt: msg.expires_at ?? null,
        });
        break;
      case DOWN.LEASE_RESULT:
        // Modern per-call requests require exact request_id correlation.
        this._settleLease(msg);
        break;
      case DOWN.LEASE_RELEASE_ACK:
        this.log('info', `[hub] 租约释放回执 lease_id=${msg.lease_id ?? ''} released=${Boolean(msg.released)}`);
        if (msg.lease_id) this.leases.delete(String(msg.lease_id));
        this._emit('lease_release_ack', msg);
        if (msg.request_id) this._settle(msg.request_id, msg);
        break;
      case 'lease_validation':
        this._settle(msg.request_id, msg);
        break;
      case DOWN.EVENT_ACK:
        // D-03：回执只用于观测/排障，成功记 info；失败记 error_code/reason 但不抛、不断线
        this._handleEventAck(msg);
        break;
      case DOWN.INSTRUCTION:
        void this._handleInstruction(msg);
        break;
      default:
        // 未知帧一律忽略（不报错、不断线），只留一条 debug 级日志
        this.log('info', `[hub] 忽略未知下行帧 type=${String(msg?.type)}`);
    }
  }

  /**
   * D-03：处理 `event_ack`。
   * `ok:false` 表示服务端拒绝了该事件（如字段非法）；本插件**不因此中断宿主**，
   * 只记录 `error_code` / `reason` 供排障，并把结果广播给内部监听者。
   */
  _handleEventAck(msg) {
    const ok = msg?.ok === true;
    const eventId = msg?.event_id ?? null;
    if (ok) {
      this.log('info', `[hub] event_ack ok id=${eventId ?? '-'} verdict=${msg?.verdict ?? '-'}`);
    } else {
      this.log(
        'warn',
        `[hub] event_ack 失败 id=${eventId ?? '-'} code=${msg?.error_code ?? '-'} reason=${String(msg?.reason ?? '')}`,
      );
    }
    this._emit('event_ack', {
      eventId,
      ok,
      verdict: msg?.verdict ?? null,
      reason: msg?.reason ?? '',
      errorCode: msg?.error_code ?? null,
    });
  }

  /**
   * 按 request_id 配对，旧版单请求才允许 FIFO 回退。
   * 成功时保存服务端生成的 `lease_id` 与 `resource_identity`，供释放与排障使用；
   * 失败时把 `error_code` 一并交回调用方，**不静默**。
   */
  _settleLease(msg) {
    // D-09：优先按回显的 request_id 精确配对；旧服务端不回显时回退 FIFO 队首
    const echoRequestId = msg?.request_id != null ? String(msg.request_id) : '';
    let index = -1;
    if (echoRequestId) {
      index = this._leaseWaiters.findIndex((w) => w.requestId === echoRequestId);
      if (index < 0) {
        this.log('warn', '[hub] 忽略已超时或已结束的租约请求回执');
        return;
      }
    } else {
      index = this._leaseWaiters.length === 1 && !this._leaseWaiters[0].perCall ? 0 : -1;
    }
    const waiter = index >= 0 ? this._leaseWaiters.splice(index, 1)[0] : undefined;
    if (!waiter) {
      this.log('warn', '[hub] 收到无在途请求的 lease_result，忽略');
      return;
    }
    if (waiter.timer) clearTimeout(waiter.timer);
    const leaseId = String(msg?.lease_id ?? '');
    const granted = msg?.granted === true && Boolean(leaseId) && (!waiter.perCall || msg.per_call === true);
    if (!granted && msg?.granted === true && leaseId) this.releaseLease({ leaseId });
    const result = {
      granted,
      mode: msg?.mode ?? waiter.mode ?? 'write',
      expiresAt: msg?.expires_at ?? null,
      leaseId,
      resourceIdentity: msg?.resource_identity ?? '',
      errorCode: msg?.error_code ?? (granted ? null : 'E_LEASE_PROTOCOL'),
      // 配对自检：调用方可断言 echoRequestId === requestId（e2e 用）
      requestId: waiter.requestId,
      echoRequestId: echoRequestId || null,
      path: waiter.path,
    };
    if (granted && leaseId) {
      if (waiter.probe) this.resourceProbes.set(leaseId, waiter.probe);
      this.leases.set(leaseId, {
        perCall: waiter.perCall,
        sessionId: waiter.sessionId,
        mode: result.mode,
        expiresAt: result.expiresAt,
        resourceIdentity: result.resourceIdentity,
      });
      this.log('info', `[hub] 租约已授予 lease_id=${leaseId} identity=${result.resourceIdentity || '-'}`);
    } else {
      this.log(
        'warn',
        `[hub] 租约未授予 code=${result.errorCode ?? '-'} identity=${result.resourceIdentity || '-'}`,
      );
    }
    waiter.resolve(result);
  }

  /**
   * 处理 Hub 下发的控制指令（C 档 / T22 回滚写回）。
   *
   * 回执必须**如实**：能执行 ok:true；做不到 ok:false + reason + error_code。
   * T22 回滚写回需要把"逐项结果"带回服务端（`POST /rollback` 的 `results[]` 要反映
   * 插件写回后的真实结果），因此允许处理器返回对象：
   * `{ok, result:'success'|'failed'|'conflict', reason, error_code?, operation_id?, path?,
   *   content_digest?, noop?, removed?}`——这些字段会并进 `instruction_ack`。
   *
   * 处理器返回 `undefined` 表示**不认领**该指令（例如回滚模块关闭时），此时按
   * "能力不支持"回执，绝不当成执行成功。
   */
  async _handleInstruction(instr) {
    if (instr.action === 'verify_file') {
      const args = instr.args || {};
      try {
        await this.validateRollbackLease(args.lease_id, args.path, args.session_id, 'read');
        const evidence = readVerificationFile(args.path, this.workspaceRoot, args.include_text === true);
        this._sendRaw({ type: UP.INSTRUCTION_ACK, instruction_id: instr.instruction_id, ok: true, evidence });
      } catch {
        this._sendRaw({ type: UP.INSTRUCTION_ACK, instruction_id: instr.instruction_id, ok: false,
          error_code: 'E_EVIDENCE_UNAVAILABLE' });
      }
      return;
    }
    let ok = false;
    let reason = 'C 档未实现：本插件不执行 pause/resume（control=false）';
    let errorCode = 'E_CAPABILITY_UNSUPPORTED';
    /** @type {Record<string, unknown>} ack 里的附加明细（回滚结果等） */
    const details = {};
    if (typeof this.onInstruction === 'function') {
      try {
        const outcome = await this.onInstruction(instr);
        if (outcome === true) {
          ok = true;
          reason = 'executed';
          errorCode = null;
        } else if (outcome && typeof outcome === 'object') {
          ok = outcome.ok === true;
          reason = String(outcome.reason ?? (ok ? 'executed' : '未执行'));
          errorCode = outcome.error_code ?? (ok ? null : 'E_INSTRUCTION_FAILED');
          // 回滚写回的逐项明细（只透传已知字段，避免把任意对象塞进 ack）
          for (const key of [
            'action', 'result', 'operation_id', 'path', 'content_digest',
            'noop', 'removed', 'mode', 'triggered_by', 'instruction_id',
          ]) {
            if (outcome[key] !== undefined) details[key] = outcome[key];
          }
        } else if (outcome === false || outcome === undefined) {
          // 不认领/明确失败：保持 ok:false + 原因（不假装执行）
          if (outcome === undefined) {
            reason = `该指令不由本插件处理（action=${String(instr?.action ?? '')}）`;
          }
        }
      } catch (err) {
        reason = `执行失败：${String(err)}`;
        errorCode = 'E_INSTRUCTION_FAILED';
      }
    }
    // D-03：回执必须如实（能执行 ok:true；做不到 ok:false + reason + error_code）
    this._sendRaw({
      type: UP.INSTRUCTION_ACK,
      instruction_id: instr?.instruction_id,
      ok,
      reason,
      ...(errorCode ? { error_code: errorCode } : {}),
      // T22：回滚写回的逐项结果（服务端 `POST /rollback` 据此汇总 success/failed/conflict）
      ...details,
    });
    this.lastInstruction = { instruction: instr, ok, reason, errorCode, details };
    this._emit('instruction', { instruction: instr, ok, reason, errorCode, details });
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
    // §5.2：event 帧带 event_id，服务端在 event_ack 里回传同一个 id，便于排障对齐
    const msg = { type: UP.EVENT, event_id: shortId('ev'), event };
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
   * @param {string} [req.path]       文件类必填（D-02：缺 path 不要发空 path permit）
   * @param {'read'|'write'} [req.operation] 文件类必填；命令类可省略
   * @param {boolean} [req.destructive] 命令类：**命令位**命中 deny 词集（B17f；不含原文）
   * @param {string[]} [req.riskTokens] 命中的词表词（三态并集，不含命令原文）
   * @param {string[]} [req.softRiskTokens] 参数位/引号字面量的降级证据（只记录，不参与裁决）
   * @param {'on'|'off'} [req.commandGuard] 命令纳管状态（B15/B17f）
   * @param {boolean} [req.inGuardList] 命令工具是否在纳管名单内
   * @param {string} [req.riskTokensVersion] 词表版本（三端一致可追溯）
   * @param {boolean} [req.parsed] 命令串是否可解析（false → 服务端 unparsable_action）
   * @param {string} [req.callId] DSH 工具调用 id（与审计/工具结果对齐）
   * @param {string} [req.operationId] T21 操作标识（三段共用；缺省回落到 callId）
   * @param {number} [req.timeoutMs]  0 = 无限期（无损暂停）；缺省用 permitTimeoutMs
   * @param {AbortSignal} [req.signal] 用户 stop / 回合取消时中止等待
   * @returns {Promise<{decision: string, reason: string, errorCode: string|null}>}
   */
  async requestPermit(req) {
    let timeoutMs = normalizeTimeout(req.timeoutMs, this.permitTimeoutMs, this.log);
    if (!this.ready && !req.leaseId) {
      timeoutMs = await this._remainingBudget(req.signal, timeoutMs);
    }
    // T21：操作标识以调用方给的 operation_id 为准；缺省回落到 call_id（同一次工具调用同值）
    const operationId = String(req.operationId || req.callId || '').trim();
    return this._request({
      what: 'permit',
      timeoutMs,
      signal: req.signal,
      build: (id) => ({
        type: UP.PERMIT_REQUEST,
        request_id: id,
        session_id: req.sessionId,
        ...(req.runtimeId ? { runtime_id: req.runtimeId } : {}),
        tool: req.tool,
        args_digest: digest(req.args ?? null),
        // D-01：路径上下文随帧上报（服务端仍可用同一连接 hello 的声明兜底）
        client_os: this.clientOs,
        ...(this.workspaceRoot ? { workspace_root: this.workspaceRoot } : {}),
        // D-02：文件类必须带 operation 与 path；命令类两者都可省略
        ...(req.operation ? { operation: req.operation } : {}),
        ...(req.path ? { path: req.path } : {}),
        ...(req.leaseId ? { lease_id: req.leaseId } : {}),
        ...(req.targets ? { file_targets: req.targets } : {}),
        // B17f：命令工具的三态特征 + 版本 + 可解析性（只报特征，不含命令原文）
        ...(req.destructive !== undefined ? { destructive: Boolean(req.destructive) } : {}),
        ...(req.purpose==='test'?{command_purpose:'test'}:{}),
        ...(Array.isArray(req.riskTokens) ? { risk_tokens: req.riskTokens } : {}),
        ...(Array.isArray(req.softRiskTokens) && req.softRiskTokens.length > 0
          ? { soft_risk_tokens: req.softRiskTokens }
          : {}),
        ...(req.commandGuard ? { command_guard: String(req.commandGuard) } : {}),
        ...(req.inGuardList !== undefined ? { in_guard_list: Boolean(req.inGuardList) } : {}),
        ...(req.riskTokensVersion ? { risk_tokens_version: String(req.riskTokensVersion) } : {}),
        ...(req.parsed !== undefined ? { parsed: Boolean(req.parsed) } : {}),
        // B17f：call_id 与工具调用对齐（审计/排障，不含原文）
        ...(req.callId ? { call_id: String(req.callId) } : {}),
        // T21：操作账本的关联线索（= call_id 或插件生成的稳定标识）；
        // 观测段/结果段带同一个值，服务端据此归并三段
        ...(operationId ? { operation_id: operationId } : {}),
        timeout_ms: timeoutMs,
      }),
    });
  }

  /**
   * C 档：申请文件租约（写操作前必须调用，§5.4）。
   *
   * perCall 用于受管文件操作；服务端必须确认独立调用租约能力。
   * 旧接口保留会话级语义，无 request_id 的响应只兼容单个旧式请求。
   *
   * @returns {Promise<{granted: boolean, mode: string, expiresAt: number|null,
   *                    leaseId: string, resourceIdentity: string, errorCode: string|null}>}
   */
  async requestLease(req) {
    let timeoutMs = normalizeTimeout(req.timeoutMs, this.permitTimeoutMs, this.log);
    if (!this.ready) {
      timeoutMs = await this._remainingBudget(req.signal, timeoutMs);
    }
    if (!this.ready) {
      const err = new Error('hub 未连接，无法发起 lease 请求');
      err.code = 'HUB_OFFLINE';
      return Promise.reject(err);
    }
    if (req.signal?.aborted) {
      const err = new Error('lease 请求已被取消');
      err.code = 'ABORTED';
      return Promise.reject(err);
    }
    const requestId = shortId('lease');
    const probe = this.resourceIdentityEnabled
      ? this.identities.prepare(req.path, this.workspaceRoot, req.sessionId, req.mode || 'write') : undefined;
    const msg = {
      type: UP.LEASE_REQUEST,
      per_call: req.perCall === true,
      resource: probe?.evidence,
      // D-09 / D-4：请求级 id，服务端在 lease_result 里原样回显，用于精确配对
      request_id: requestId,
      session_id: req.sessionId,
      path: req.path,
      mode: req.mode ?? 'write',
      ttl_ms: req.ttlMs ?? 30_000,
      client_os: this.clientOs,
      ...(this.workspaceRoot ? { workspace_root: this.workspaceRoot } : {}),
    };
    return new Promise((resolve, reject) => {
      const waiter = { requestId, resolve, reject, timer: null, path: req.path, mode: msg.mode,
        perCall: msg.per_call, probe, sessionId: req.sessionId };
      if (timeoutMs > 0) {
        waiter.timer = setTimeout(() => {
          this._dropLeaseWaiter(waiter);
          const err = new Error('lease 请求超时');
          err.code = 'TIMEOUT';
          reject(err);
        }, timeoutMs);
      }
      this._leaseWaiters.push(waiter);
      if (!this._sendRaw(msg)) {
        this._dropLeaseWaiter(waiter);
        const err = new Error('hub 未连接，lease 请求发送失败');
        err.code = 'HUB_OFFLINE';
        reject(err);
      }
    });
  }

  /**
   * 释放文件租约：**优先按编号**（D-04），没有编号时回退 `path + session_id`。
   * @returns {boolean} 是否已发出（回执见 `lease_release_ack`）
   */
  releaseLease({ leaseId, sessionId, path } = {}) {
    if (leaseId) {
      this.leases.delete(leaseId);
      return this._sendRaw({ type: UP.LEASE_RELEASE, lease_id: leaseId });
    }
    return this._sendRaw({
      type: UP.LEASE_RELEASE,
      session_id: sessionId,
      path: path ?? '',
    });
  }

  holdsLease(id) {
    return this.ready && this.leases.has(id);
  }

  async releaseFileLease(id) {
    this.leases.delete(id);
    this.resourceProbes.delete(id);
    if (!this.ready) return;
    try {
      await this._request({ what: 'lease-release', timeoutMs: 8000,
        build: request_id => ({ type: UP.LEASE_RELEASE, lease_id: id, request_id }) });
    } catch {
      this.log('warn', '[hub] 文件租约释放未确认，等待 TTL 到期');
    }
  }

  async validateFileLease(id, path) {
    if (!this.holdsLease(id)) throw new Error('E_LEASE_LOST');
    const probe = this.resourceProbes.get(id);
    probe?.check();
    const context = this.leases.get(id);
    await this.verifyLease(id, path, context?.sessionId, context?.mode || 'write', probe?.evidence);
    probe?.check();
  }

  async validateRollbackLease(id, path, sessionId, mode = 'write') {
    if (!id || !this.ready) throw new Error('E_FILE_LEASE_REQUIRED');
    const probe = this.resourceIdentityEnabled ? this.identities.prepare(path, this.workspaceRoot, sessionId, 'read', false) : undefined;
    probe?.check();
    await this.verifyLease(id, path, sessionId, mode, probe?.evidence);
    probe?.check();
  }

  async verifyLease(id, path, sessionId, mode, resource) {
    const result = await this._request({ what: 'lease-validate', timeoutMs: 8000,
      build: request_id => ({ type: 'lease_validate', request_id, lease_id: id, path,
        session_id: sessionId, mode, client_os: this.clientOs, workspace_root: this.workspaceRoot, resource }) });
    if (!result.granted) throw new Error(result.error_code || 'E_LEASE_LOST');
  }

  completeFileLease(id) {
    try { this.resourceProbes.get(id)?.complete(); }
    catch { /* Failed reads cannot establish a known resource version. */ }
  }

  /** 已持有的租约快照（排障用）。 */
  listLeases() {
    return [...this.leases.entries()].map(([leaseId, info]) => ({ leaseId, ...info }));
  }

  /** 从在途队列里移除一个租约等待者（不 resolve/reject）。 */
  _dropLeaseWaiter(waiter) {
    const idx = this._leaseWaiters.indexOf(waiter);
    if (idx >= 0) this._leaseWaiters.splice(idx, 1);
    if (waiter.timer) clearTimeout(waiter.timer);
  }

  /**
   * 统一「发请求 + 等同 id 响应」。未连接时立即拒绝（带 `code`），由上层按 policy 收口。
   *
   * F-019 超时语义：`timeoutMs === 0` → **不设定时器**（无损暂停，可无限期）；
   * `> 0` → 按该期限收口；负数/非数由 `normalizeTimeout` 回落缺省并告警。
   */
  _request({ build, signal, what, timeoutMs }) {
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
      const timer = timeoutMs > 0
        ? setTimeout(() => {
            this._cleanupPending(id);
            const err = new Error(`${what} 请求超时（${timeoutMs}ms）`);
            err.code = 'TIMEOUT';
            reject(err);
          }, timeoutMs)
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
    // D-04：断线时在途租约请求也要收口，否则调用方永久挂起
    for (const waiter of [...this._leaseWaiters]) {
      this._dropLeaseWaiter(waiter);
      const err = new Error(reason);
      err.code = 'HUB_DISCONNECTED';
      waiter.reject(err);
    }
  }
}

/**
 * F-019：归一化超时参数。
 * - `undefined` / `null` → 缺省值；
 * - `0` → 无限期（调用方不再挂定时器）；
 * - `> 0` → 原值；
 * - 负数 / NaN / 非数 → 回落缺省并告警（不静默）。
 *
 * @param {unknown} raw
 * @param {number} fallback 缺省毫秒数
 * @param {(level: string, msg: string) => void} log
 * @returns {number}
 */
function normalizeTimeout(raw, fallback, log) {
  if (raw === undefined || raw === null) return fallback;
  const n = Number(raw);
  if (!Number.isFinite(n) || n < 0) {
    log('warn', `[hub] 非法 timeout_ms=${String(raw)}，回落到缺省 ${fallback}ms`);
    return fallback;
  }
  return n;
}
