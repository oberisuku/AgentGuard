/**
 * AgentGuard Hook 插件（CodeArts / OpenCode Plugin 格式）。
 *
 * 官方 Hook 要点：导出 `async ({...}) => ({ "事件名": async (input, output) => {...} })`；
 * 加载于 `./.codeartsdoer/plugin`，依赖 `./.codeartsdoer/package.json`；不支持热加载，改后重启 IDE。
 *
 * 2026-12-04 修正（接通 CodeArts 真实执行链路）：
 *  - 受支持的文件读/写操作（read/write）纳入执行前拦截，await permit 带 operation。
 *  - 命令类工具继续走 L4 危险检测路径（无 operation）；glob/list 等仅观测不拦截。
 *  - 首个文件操作前通过 REST 绑定任务；ask 创建待审批申请，由操作者确认后重试。
 *  - permit 超时兜底 fail-closed（Hub 不可达/超时默认阻断）。
 *
 * 2026-12-11 安全加固（T15/T16/T21/T22，与 codex/dsh 统一契约，见 design_security_hardening.md）：
 *  - T15：message_added 上报"消息追加序号" sequence（非消息事件不计数），修复源事件序号误报。
 *  - T16：hello/session_start 声明 report_body（正文是否上报），供服务端判可验证性等级与双端一致。
 *  - T21：观测/许可/执行结果三段复用同一 operation_id，执行结果如实上报 state（含被拦的 not_executed）。
 *  - T22：写类工具执行前把文件内容快照放进 fs_write_intent 一帧上传；写成功后结果段带写后文件指纹；
 *        收到服务端 `rollback_restore` 指令时做安全校验后原子写回，并用 instruction_ack 回执。
 */
import { createHash, randomUUID } from 'node:crypto';
import { readFileSync, writeFileSync, renameSync, unlinkSync, statSync, watchFile, unwatchFile } from 'node:fs';
import { isAbsolute, resolve, relative } from 'node:path';
import { HubClient, type HubEvent, type Instruction } from './hub_client.js';
import { RestClient } from './rest_client.js';
import { loadBuildVersion, loadRuntimeConfig } from './runtime_config.js';
import { readVerificationFile, verifyRollbackPath } from './resource_identity.js';
import { managedProfile, ownsChat, profilePath, readSpaceProfile, type SpaceProfile } from './space_profile.js';
import {
  extractFilePath,
  isCommandTool,
  resolveOperation,
} from './path_args.js';
import { MessageDeduper, identityOf } from './message_identity.js';
import { authorizeFileCall, finishFileCall, type FileLease } from './tool_call_once.js';
import { HttpPollingApprovalPort, type ApprovalRequest } from './approval.js';
import { analyzeCommandRisk, RISK_TOKENS_VERSION, type CommandVocabulary } from './command_risk.js';
import {
  MessageSequencer,
  buildMessagePayload,
  buildToolResultPayload,
  computeOperationId,
  contentDigestOfBytes,
  normalizeDigest,
  decideRollback,
} from './security_hardening.js';

// 命令风险词表已抽到 ./command_risk.js（与服务端 spec 10.4.1 三类词表口径对齐，B17g）。

// F-007：客户端消息去重（有界 LRU）。chat.message 与 transform 共用，
// 避免 transform 每轮把整段历史重复上报。
const BUILD_VERSION = loadBuildVersion();
const legacyRuntimeId = randomUUID();

/** 从工具参数里尽力取"文件路径"（统一委托给纯函数，保证各钩子口径一致）。 */
function extractPath(args: any): string {
  return extractFilePath(args);
}

/** 只在命令类工具上、按“命令位”分词判风险，并给出 parsed / soft / 本地三态结论（三端统一口径）。 */
function detectRisk(tool: string, args: any, vocabulary?: CommandVocabulary): {
  destructive: boolean; riskTokens: string[]; softRiskTokens: string[]; parsed: boolean;
  localDecision: 'allow' | 'ask' | 'deny'; basis: string; riskTokensVersion: string;
} {
  if (!isCommandTool(tool)) {
    return { destructive: false, riskTokens: [], softRiskTokens: [], parsed: false, localDecision: 'allow', basis: '', riskTokensVersion: RISK_TOKENS_VERSION };
  }
  return analyzeCommandRisk(args, vocabulary);
}


interface HostContext {
  worktree?: string;
  directory?: string;
  client?: {
    session?: {
      get?: (input: { path: { id: string } }) => Promise<{ data?: { id?: string; title?: string } }>;
    };
  };
}

function createHooks(ctx: HostContext, profile?: SpaceProfile | null) {
  const runtimeId = profile ? randomUUID() : legacyRuntimeId;
  const config = loadRuntimeConfig(ctx, profile);
  const configuredTask = config.taskId;
  const context = { client_os: config.clientOs, workspace_root: config.workspaceRoot, host: config.host };
  const bindingContext = { ...context, runtime_id: runtimeId };
  const reportBodyStr: 'on' | 'off' = config.reportBody ? 'on' : 'off';

  /** 目标是否落在当前工作区内（回滚写回的安全红线：绝不写工作区之外的文件）。 */
  function isWithinWorkspace(target: string): boolean {
    try {
      const root = resolve(config.workspaceRoot);
      const resolved = resolve(target);
      const rel = relative(root, resolved);
      return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel);
    } catch {
      return false;
    }
  }

  /**
   * T22：处理服务端下发的回滚写回指令（跨机：服务端在 ECS、文件在本机）。
   * 安全约束（与 codex/dsh 统一）：
   *  - 只认领 `rollback*` 指令；缺 triggered_by 一律拒绝（"零自动改动"的最后防线）；
   *  - 只写工作区内的绝对路径；先做冲突/摘要校验，再"写临时文件 + 改名"原子替换，最后读回校验；
   *  - 无论成功失败，都用 instruction_ack 回执，并落一条 file_edited{rollback:true} 审计事件。
   */
  async function handleRollback(ins: Instruction): Promise<void> {
    if (!ins || typeof ins.action !== 'string' || !ins.action.startsWith('rollback')) return;
    const args = (ins.args ?? {}) as Record<string, unknown>;
    const targetSession = typeof args.session_id === 'string' ? args.session_id : config.sessionId;
    const opId = typeof args.operation_id === 'string' ? args.operation_id : '';
    const filePath = typeof args.path === 'string' ? args.path : '';
    const trigger = typeof args.triggered_by === 'string' ? args.triggered_by : '';
    const ack = (patch: Record<string, unknown>) => {
      try {
        h.instructionAck(ins.instruction_id, { action: ins.action, operation_id: opId,
          path: filePath, triggered_by: trigger, ...patch });
      } catch { /* 连接断开时回报失败，不影响本地处理 */ }
    };
    const audit = (patch: Record<string, unknown>) => {
      try {
        h.event({ session_id: targetSession, agent: 'codearts', type: 'file_edited',
          timestamp: Date.now() / 1000, payload: { rollback: true,
            rollback_mode: typeof args.mode === 'string' ? args.mode : 'file_chain',
            operation_id: opId, instruction_id: ins.instruction_id, triggered_by: trigger, ...patch } });
      } catch { /* 忽略审计上报失败 */ }
    };
    // 1) 触发主体：没有用户触发就不允许改动文件（系统内不存在"自动回滚"）。
    if (!trigger) {
      ack({ ok: false, result: 'failed', error_code: 'E_ROLLBACK_NO_TRIGGER', reason: '缺少用户触发主体' });
      return;
    }
    // 2) 路径必须是工作区内的绝对路径。
    if (!filePath || !isAbsolute(filePath) || !isWithinWorkspace(filePath)) {
      ack({ ok: false, result: 'failed', error_code: 'E_ROLLBACK_BAD_PATH', reason: '目标路径非法或越出工作区' });
      return;
    }
    try {
      verifyRollbackPath(filePath, config.workspaceRoot);
      await h.validateRollbackLease(typeof args.lease_id === 'string' ? args.lease_id : '', filePath, targetSession);
      verifyRollbackPath(filePath, config.workspaceRoot);
    } catch (error) {
      ack({ ok: false, result: 'failed', error_code: 'E_ROLLBACK_RESOURCE', reason: String(error) });
      return;
    }
    let current: Buffer | null = null;
    try { current = readFileSync(filePath); } catch { current = null; }
    const currentDigest = current ? contentDigestOfBytes(current) : null;
    // 用纯函数统一判定：触发主体 / 路径 / 冲突 / 移除 / 摘要自洽 / 幂等。
    const decision = decideRollback(args, currentDigest, isAbsolute(filePath) && isWithinWorkspace(filePath));
    if (!decision.ok) {
      ack({ ok: false, result: decision.result, error_code: decision.errorCode, reason: decision.reason });
      audit({ result: decision.result });
      return;
    }
    // 移除分支（操作前文件不存在时的回滚）。
    if (decision.action === 'remove') {
      if (decision.noop) {
        ack({ ok: true, result: 'success', noop: true, removed: true });
        audit({ result: 'success', noop: true, removed: true });
        return;
      }
      try {
        unlinkSync(filePath);
        ack({ ok: true, result: 'success', removed: true });
        audit({ result: 'success', removed: true });
      } catch (error) {
        ack({ ok: false, result: 'failed', reason: String((error as Error)?.message ?? error) });
        audit({ result: 'failed' });
      }
      return;
    }
    // 写回分支：幂等则跳过，否则"写临时文件 + 改名"原子替换并读回校验。
    if (decision.noop) {
      ack({ ok: true, result: 'success', noop: true, content_digest: decision.contentDigest });
      audit({ result: 'success', noop: true, content_digest: decision.contentDigest });
      return;
    }
    const contentBuf = decision.contentBuf as Buffer;
    const expected = decision.contentDigest as string;
    const tmp = filePath + '.agentguard-restore-' + randomUUID().slice(0, 8);
    try {
      writeFileSync(tmp, contentBuf);
      renameSync(tmp, filePath);
      const after = contentDigestOfBytes(readFileSync(filePath));
      if (after !== expected) throw new Error('写回后摘要不一致');
      ack({ ok: true, result: 'success', content_digest: after });
      audit({ result: 'success', content_digest: after });
    } catch (error) {
      try { unlinkSync(tmp); } catch { /* 临时文件可能已改名或不存在 */ }
      ack({ ok: false, result: 'failed', reason: String((error as Error)?.message ?? error) });
      audit({ result: 'failed' });
    }
  }

  const h = new HubClient({ url: config.wsUrl, agent: 'codearts', sessionId: config.sessionId,
    pluginVersion: BUILD_VERSION, context, reportBody: reportBodyStr, reportBodySource: 'config',
    onInstruction: async (ins) => {
      if (ins.action !== 'verify_file') return handleRollback(ins);
      const args = ins.args || {};
      try {
        const path = String(args.path || ''), session = String(args.session_id || '');
        await h.validateRollbackLease(String(args.lease_id || ''), path, session, 'read');
        const evidence = readVerificationFile(path, config.workspaceRoot, args.include_text === true);
        h.instructionAck(ins.instruction_id, { ok: true, evidence });
      } catch {
        h.instructionAck(ins.instruction_id, { ok: false, error_code: 'E_EVIDENCE_UNAVAILABLE' });
      }
    } });
  const rest = new RestClient({ baseUrl: config.baseUrl, token: config.token });
  const sessions = new Map<string, ReturnType<typeof sessionHooks>>();
  let vocabulary: CommandVocabulary | undefined;
  let refreshAfter = 0;
  async function commandVocabulary() {
    if (Date.now() >= refreshAfter) {
      refreshAfter = Date.now() + 2000;
      try {
        const loaded = await rest.getCommandVocabulary();
        if (Array.isArray(loaded.deny_tokens) && Array.isArray(loaded.ask_tokens)
            && Array.isArray(loaded.allow_tokens) && typeof loaded.risk_tokens_version === 'string') {
          vocabulary = loaded as unknown as CommandVocabulary;
        }
      } catch {
        // Preserve the last vocabulary on a temporary Hub outage.
      }
    }
    return vocabulary;
  }
  let connectionVersion = 0;
  h.onReady(() => { connectionVersion++; });
  h.connect();

  interface HostToolPart {
    type?: string;
    tool?: string;
    callID?: string;
    sessionID?: string;
    state?: { status?: string };
  }

  interface HostEvent {
    type: string;
    properties?: { info?: { id?: string; title?: string }; part?: HostToolPart; sessionID?: string };
  }

  function sessionHooks(sessionId: string, initialTitle: string) {
    let taskId = configuredTask;
    const messageDeduper = new MessageDeduper(1024);
    const permitScope = createHash('sha256').update(JSON.stringify([
      config.baseUrl, config.wsUrl, config.workspaceRoot, sessionId, taskId,
    ])).digest('hex');
    const requestPermit = (req: Parameters<HubClient['permit']>[0]) =>
      h.permit({ ...req, sessionId, runtimeId });

    // T15：本会话独立的消息追加序号计数器；仅消息 +1，非消息事件不占用。
    const sequencer = new MessageSequencer();
    let seqSeeded = false;
    async function seedSequence(): Promise<void> {
      if (seqSeeded) return;
      seqSeeded = true;
      try {
        const v = await rest.getMessageSeq(sessionId);
        if (typeof v === 'number') sequencer.reseed(v);
      } catch { /* 读不到就从 1 开始，服务端会按旧格式解释降级 */ }
    }

    type TerminalResult = { input: object; error?: string; contentDigest?: string };
    type Execution = { tool: string; operationId: string; path: string; allowed: boolean; terminal?: TerminalResult; lease?: FileLease };
    const pendingCalls = new Map<string, Execution>();
    const pendingInputs = new WeakMap<object, Execution>();

    function executionFor(input: object, callId: string | undefined) {
      return callId ? pendingCalls.get(callId) : pendingInputs.get(input);
    }

    function forgetExecution(input: object, callId: string | undefined, execution: Execution) {
      if (executionFor(input, callId) !== execution) return;
      if (callId) pendingCalls.delete(callId);
      else pendingInputs.delete(input);
    }

    function rememberExecution(input: object, callId: string | undefined, execution: Execution): Execution {
      const current = executionFor(input, callId);
      if (current?.operationId === execution.operationId && current?.tool === execution.tool) return current;
      if (callId) {
        pendingCalls.set(callId, execution);
        if (pendingCalls.size > 2048) {
          for (const [id, call] of pendingCalls) {
            if (resolveOperation(call.tool) === null) { pendingCalls.delete(id); break; }
          }
        }
      } else if (input && typeof input === 'object') {
        pendingInputs.set(input, execution);
      }
      return execution;
    }

    async function flushExecution(input: object, callId: string | undefined, execution: Execution) {
      if (!execution.allowed || !execution.terminal || executionFor(input, callId) !== execution) return;
      const { tool, operationId } = execution;
      const { error, input: terminalInput, contentDigest } = execution.terminal;
      forgetExecution(input, callId, execution);
      finishFileCall(permitScope, terminalInput, tool);
      const payload = buildToolResultPayload({
        tool, operationId, callId, ok: error === undefined, error,
      });
      if (contentDigest) payload.content_digest = contentDigest;
      h.event(mkEvent('tool_result', payload));
      if (error === undefined) execution.lease?.complete();
      await execution.lease?.release();
    }

    async function reportExecution(input: object, tool: string, callId: string | undefined, error?: string) {
      const execution = executionFor(input, callId);
      if (!execution || execution.tool !== tool || execution.terminal) return;
      const terminal: TerminalResult = { input, error };
      if (error === undefined && resolveOperation(tool) === 'write' && execution.path) {
        try {
          terminal.contentDigest = contentDigestOfBytes(readFileSync(execution.path));
        } catch { /* An unreadable target cannot provide a write digest. */ }
      }
      execution.terminal = terminal;
      await flushExecution(input, callId, execution);
    }

    async function reportHostToolError(part: HostToolPart) {
      if (part.type !== 'tool' || part.state?.status !== 'error'
          || !part.callID || !part.tool) return;
      // The host publishes a terminal tool part even when execute() throws before the after hook.
      // Its error text can include workspace contents. The state and call identity are sufficient.
      await reportExecution(part, part.tool, part.callID, '宿主报告工具执行失败');
    }

    function mkEvent(type: HubEvent['type'], payload: Record<string, unknown>): HubEvent {
      return { session_id: sessionId, agent: 'codearts', type, timestamp: Date.now() / 1000, payload: { ...payload, runtime_id: runtimeId } };
    }

    // T16：会话建立后声明一次数据源策略（正文是否上报），供服务端判双端一致/可验证性。
    let sessionStarted = false;
    function emitSessionStart(): void {
      if (sessionStarted) return;
      sessionStarted = true;
      const reportBody = config.reportBody && h.permitsMessageBody() ? 'on' : 'off';
      h.event(mkEvent('session_start', { ...context, data_source: { report_body: reportBody, source: 'config' } }));
    }

    /**
     * T22：写类工具执行前采集目标文件当前内容，放进 fs_write_intent 一帧上传（跨机）。
     * snapshot_state 词表：captured/missing/too_large/binary/directory/unreadable；
     * 只有 captured 可回滚，missing 表示"操作前不存在"（回滚时应 remove）。
     * 采集失败绝不阻断正常写——如实上报状态即可。
     */
    function captureAndEmitSnapshot(tool: string, operationId: string, filePath: string): void {
      if (!filePath) return;
      let snapshotState = 'captured';
      let fileExisted = true;
      let content: string | undefined;
      let contentDigest: string | undefined;
      let contentBytes: number | undefined;
      try {
        const stat = statSync(filePath);
        contentBytes = stat.size;
        if (stat.isDirectory()) {
          snapshotState = 'directory';
        } else if (stat.size > 1024 * 1024) {
          snapshotState = 'too_large';
        } else {
          const buf = readFileSync(filePath);
          const text = buf.toString('utf8');
          // 文本能原样往返才算"可回滚文本"；否则视为二进制，不传正文只传摘要。
          if (Buffer.from(text, 'utf8').equals(buf)) {
            content = text;
            contentDigest = contentDigestOfBytes(buf);
          } else {
            snapshotState = 'binary';
            contentDigest = contentDigestOfBytes(buf);
          }
        }
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
          snapshotState = 'missing';
          fileExisted = false;
        } else {
          snapshotState = 'unreadable';
        }
      }
      h.event(mkEvent('fs_write_intent', { tool, path: filePath, operation_id: operationId,
        write_intent: true,
        ...(content !== undefined ? { content } : {}),
        ...(contentDigest ? { content_digest: contentDigest } : {}),
        snapshot_state: snapshotState, file_existed: fileExisted,
        ...(contentBytes !== undefined ? { content_bytes: contentBytes } : {}) }));
    }

    /** T21：操作被拦（拒绝/审批失败/未执行）时如实上报 not_executed，绝不误报成功。 */
    function emitNotExecuted(tool: string, operationId: string, reason: string, by: string): void {
      try {
        h.event(mkEvent('tool_result', { tool, operation_id: operationId, state: 'not_executed', ok: false, reason, by }));
      } catch { /* 忽略 */ }
    }

    let binding: Promise<void> | undefined;
    let boundVersion = -1;
    let title = initialTitle;
    let boundTitle = '';
    function ensureBound(): Promise<void> {
      if (binding && boundVersion === connectionVersion && boundTitle === title) return binding;
      boundVersion = connectionVersion;
      boundTitle = title;
      const fields = { ...bindingContext, ...(title ? { conversation_title: title } : {}) };
      const pending = (binding?.catch(() => undefined) ?? Promise.resolve())
        .then(async () => {
          if (configuredTask) await rest.bindSession(sessionId, configuredTask, fields);
          else taskId = await rest.registerWorkspace(sessionId, fields);
        })
        .then(() => { emitSessionStart(); })
        .catch((error) => {
          if (binding === pending) binding = undefined;
          throw error;
        });
      binding = pending;
      return pending;
    }

    async function setTitle(value: unknown, onlyIfMissing = false) {
      if (onlyIfMissing && title) return;
      const nextTitle = typeof value === 'string' ? value.trim().slice(0, 160) : '';
      if (!nextTitle || nextTitle === title) return;
      title = nextTitle;
      await ensureBound().catch(console.warn);
    }

    /** Web 控制台地址（B08 引导跳转 / B09 打开 Web 共用）。 */
    function webConsoleUrl(): string {
      return `${config.baseUrl}/ui/`;
    }

    /** 计算审批等待上限：优先用后端给的 expires_at（秒/毫秒时间戳），否则默认 120s，并封顶 120s。 */
    function approvalWaitMs(expiresAt?: number): number {
      const cap = 120000;
      if (!expiresAt) return cap;
      const remain = expiresAt > 1e12 ? expiresAt - Date.now() : expiresAt * 1000 - Date.now();
      return Math.max(1, Math.min(cap, Math.floor(remain)));
    }

    /**
     * B08：ask 时等待审批结论（不再“立即抛错”）。
     *  - 只等待/读取结论，绝不自行 decide（exec 身份不可自批，批准必须由 admin 在 Web/弹窗完成）。
     *  - confirm → 返回，由调用方重放 permit；reject/cancel/timeout → 抛可读错误（超时默认不放行）。
     *  - 无 approval_id 时，兜底从 GET /approvals/pending 匹配本会话的 Waiting 记录。
     */
    async function awaitApproval(req: ApprovalRequest, expiresAt?: number): Promise<void> {
      let approvalId = req.approvalId;
      if (!approvalId) {
        try {
          const pending = await rest.listPendingApprovals({ sessionId });
          const match = pending.items.find((it) => {
            const state = String(it.state ?? '').toLowerCase();
            return state.includes('wait') && (!req.tool || it.tool === req.tool);
          });
          if (match) approvalId = String(match.approval_id);
        } catch (error) {
          console.warn('[AgentGuard] 查询待审批列表失败：', String(error));
        }
      }
      // 兜底（向后兼容）：Hub 未提供审批状态机记录（无 approval_id 且 pending 无匹配）时，
      // 回退旧闭环——生成授权记录并提示“去管理终端审批后重试”，保证 B05 未就绪时仍可用。
      if (!approvalId) {
        if (!req.path || !req.operation) {
          throw new Error(`AgentGuard 需人工确认：${req.reason}`);
        }
        const authId = await rest.createAuthorization(taskId, {
          path: req.path, sessionId, operation: req.operation, reason: req.reason, ...context,
        });
        throw new Error(`AgentGuard 等待用户审批。任务 ${taskId}，会话 ${sessionId}，申请 #${authId}。请在管理终端审批后重试。`);
      }
      const timeoutMs = approvalWaitMs(expiresAt);
      const url = `${webConsoleUrl()}#/approvals/${encodeURIComponent(approvalId)}`;
      console.info(`[AgentGuard] 待审批 #${approvalId}（${req.tool}）。可在 IDE 侧边栏或 ${url} 处理。`);
      const port = new HttpPollingApprovalPort(rest, {
        intervalMs: 1500,
        timeoutMs,
        log: (m) => console.warn('[AgentGuard]', m),
      });
      const decision = await port.request({ ...req, approvalId, sessionID: sessionId });
      if (decision === 'confirm') return;
      if (decision === 'reject') throw new Error(`AgentGuard 审批被拒绝：${req.reason || '管理员拒绝'}`);
      if (decision === 'cancel') throw new Error('AgentGuard 审批已被取消');
      throw new Error('AgentGuard 审批超时未获批准（E_APPROVAL_TIMEOUT，默认不放行）');
    }

    /**
     * AC11：命令类「离线兜底」（Hub 不可达时）。用本地三态决策，绝不在可疑时静默放行：
     *  - 只读安全命令（allow）→ 放行；
     *  - 高危命令（deny）→ 拒绝；
     *  - 可疑 / 未知（ask）→ CodeArts 离线无审批通道，**保守拒绝**（fail-closed）。
     * 文件类不走此逻辑，仍按 Hub 拒绝 fail-closed。事件带 offline_fallback 标识。
     */
    function handleOfflineCommand(tool: string, risk: { localDecision: 'allow' | 'ask' | 'deny'; basis: string }, input: any): void {
      try {
        h.event(mkEvent('approval_decided', {
          tool, ...context,
          ...(typeof input?.callID === 'string' ? { call_id: input.callID } : {}),
          by: 'offline_fallback', offline_fallback: true,
          offline_decision: risk.localDecision, offline_basis: risk.basis,
        }));
      } catch { /* 离线时事件可能发不出，忽略 */ }
      if (risk.localDecision === 'allow') return; // 放行只读安全命令
      if (risk.localDecision === 'deny') {
        throw new Error(`AgentGuard 离线兜底：命令命中高危规则已拒绝（offline_fallback: ${risk.basis}）`);
      }
      throw new Error(`AgentGuard 离线兜底：可疑命令需人工确认，当前离线无审批通道已保守拒绝（offline_fallback: ${risk.basis}）`);
    }

    console.info(`[AgentGuard] build=${BUILD_VERSION} session=${sessionId} task=${taskId || '(未配置)'}`);
    async function authorizeExecution(input: any, output: any) {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string'
        ? rawTool
        : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      const args = output?.args ?? input?.args;
      const path = extractPath(args);
      const callId = typeof input?.callID === 'string' && input.callID.trim() ? input.callID : undefined;
      const argsDigest = createHash('sha256').update(JSON.stringify({ tool, args })).digest('hex');
      // T21：三段复用同一 operation_id（call_id 优先；无则派生稳定值）。
      const operationId = computeOperationId({ callId, sessionId, tool, argsDigest });
      const execution = rememberExecution(input, callId, { tool, operationId, path, allowed: false });
      try {
        const lease = await authorizeTool(input, tool, args, path, callId, argsDigest, operationId);
        if (lease && !lease.valid()) throw new Error('E_LEASE_LOST：文件租约已失效，请重试');
        execution.lease = lease;
      } catch (error) {
        if (!execution.allowed && !execution.lease) forgetExecution(input, callId, execution);
        throw error;
      }
      execution.allowed = true;
      await flushExecution(input, callId, execution);
    }

    async function authorizeTool(input: any, tool: string, args: unknown, path: string,
                                 callId: string | undefined, argsDigest: string, operationId: string) {
      const risk = detectRisk(tool, args, isCommandTool(tool) ? await commandVocabulary() : undefined);
      const op = resolveOperation(tool);
      try {
        await ensureBound();
      } catch (error) {
        if (configuredTask && isCommandTool(tool) && error instanceof TypeError) {
          handleOfflineCommand(tool, risk, input);
          return;
        }
        throw error;
      }

      // 受支持的读/写文件操作：await permit 带 operation（无损暂停点）
      if (op !== null) {
        return authorizeFileCall(permitScope, input, tool, args, async () => {
          const check = async () => {
            const lease = await h.lease(path, op, 30000, sessionId);
            if (!lease.granted) {
              if (lease.errorCode === 'E_RESOURCE_MAPPING_PENDING')
                throw new Error('共享目录待核验，请联系管理员在网页“共享存储与挂载确认”绑定来源');
              throw new Error(lease.errorCode === 'E_LEASE_CONFLICT'
                ? 'E_LEASE_CONFLICT：文件由其他操作占用，请稍后重试' : '文件租约申请失败：' + lease.errorCode);
            }
            try {
              const perm = await requestPermit({ tool, path, callId, operationId, argsDigest,
                leaseId: lease.leaseId, operation: op, timeoutMs: 8000 });
              if (perm.decision !== 'allow') await h.releaseLeaseById(lease.leaseId);
              else await h.validateFileLease(lease.leaseId, path);
              return { perm, lease };
            } catch (error) {
              await h.releaseLeaseById(lease.leaseId);
              throw error;
            }
          };
          let stage = 'lease';
          try {
            let { perm, lease } = await check();
            if (perm.decision === 'ask') {
              stage = 'approval';
              await awaitApproval({ tool, path, operation: op, reason: perm.reason,
                approvalId: perm.approvalId }, perm.expiresAt);
              stage = 'lease';
              ({ perm, lease } = await check());
            }
            if (perm.decision !== 'allow') {
              stage = 'permit';
              throw new Error(`AgentGuard 熔断：${perm.reason}`);
            }
            try {
              if (op === 'write') captureAndEmitSnapshot(tool, operationId, path);
            } catch (error) {
              await h.releaseLeaseById(lease.leaseId);
              throw error;
            }
            return { valid: () => h.holdsLease(lease.leaseId), release: () => h.releaseLeaseById(lease.leaseId),
              complete: () => h.completeFileLease(lease.leaseId) };
          } catch (error) {
            emitNotExecuted(tool, operationId, String((error as Error)?.message ?? error), stage);
            throw error;
          }
        });
      }

      h.event(mkEvent('tool_pre_execute',
        { tool, path, operation_id: operationId, destructive: risk.destructive, risk_tokens: risk.riskTokens,
          parsed: risk.parsed, risk_tokens_version: risk.riskTokensVersion }));
      // 命令类工具：三态裁决（deny/ask/allow）。B17g 契约桩：补齐上报字段（只报特征、不报原文）。
      {
        const cmdReq = isCommandTool(tool) ? {
          tool, path, destructive: risk.destructive, riskTokens: risk.riskTokens,
          softRiskTokens: risk.softRiskTokens,
          commandGuard: true, inGuardList: true, riskTokensVersion: risk.riskTokensVersion,
          parsed: risk.parsed, callId, operationId, argsDigest, timeoutMs: 8000,
        } : { tool, path, callId, operationId, argsDigest, timeoutMs: 8000 };
        const perm = await requestPermit(cmdReq);
        if (configuredTask && perm.offline && isCommandTool(tool)) {
          // AC11：Hub 不可达 → 命令类本地三态兜底（文件类不走此分支，仍 fail-closed）。
          handleOfflineCommand(tool, risk, input);
          return;
        }
        if (perm.decision === 'ask') {
          // B17g/B08：命令类 ask 等待审批（桌面通知/Web），批准后带 call_id 重放。
          try {
            await awaitApproval({ tool, reason: perm.reason, approvalId: perm.approvalId }, perm.expiresAt);
          } catch (error) {
            emitNotExecuted(tool, operationId, String((error as Error)?.message ?? error), 'approval');
            throw error;
          }
          const retry = await requestPermit(cmdReq);
          if (retry.decision !== 'allow') {
            emitNotExecuted(tool, operationId, retry.reason, 'permit');
            throw new Error(`AgentGuard 熔断：${retry.reason}`);
          }
          return;
        }
        if (perm.decision !== 'allow') {
          emitNotExecuted(tool, operationId, perm.reason, 'permit');
          throw new Error(`AgentGuard 熔断：${perm.reason}`);
        }
      }
    }

    return {
      setTitle,
      registerWorkspace: () => ensureBound().catch(console.warn),
      reportHostToolError,
      'tool.execute.before': authorizeExecution,

      'tool.execute.after': async (input: any, output: any) => {
        const rawTool = input?.tool;
        const tool = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? rawTool?.id ?? 'unknown');
        const callId = typeof input?.callID === 'string' && input.callID.trim() ? input.callID : undefined;
        const errSrc = output && (output.error ?? output.isError ?? (output.result && output.result.error));
        const errorMsg = errSrc ? String((errSrc as { message?: unknown })?.message ?? errSrc) : undefined;
        await reportExecution(input, tool, callId, errorMsg);
      },

      'chat.message': async (input: any, output: any) => {
        try { await ensureBound(); }
        catch (error) {
          console.warn(error);
          if (!configuredTask) return;
        }
        await seedSequence();
        const m = output?.message ?? {};
        const parts: any[] = m?.parts ?? [];
        const content = typeof m.content === 'string'
          ? m.content
          : parts.map((p) => (p?.text ?? '')).join('');
        if (!content) return;
        const timestamp = typeof m.timestamp === 'number'
          ? m.timestamp
          : Date.now() / 1000;
        const id = identityOf(
          { id: m.id, role: m.role, content, timestamp }, timestamp);
        if (!messageDeduper.shouldSend(id)) return;
        // T15 序号只在真正发送新消息时自增（去重后的历史不占号）。
        const payload = buildMessagePayload({
          role: m.role ?? 'user', content, timestamp, sequence: sequencer.next(),
          reportBody: config.reportBody && h.permitsMessageBody(),
        });
        h.event(mkEvent('message_added', { ...payload, message_id: id }));
      },

      'experimental.chat.messages.transform': async (input: any, output: any) => {
        try { await ensureBound(); }
        catch (error) {
          console.warn(error);
          if (!configuredTask) return;
        }
        await seedSequence();
        const msgs: any[] = output?.messages ?? [];
        for (const item of msgs) {
          const info = item?.info ?? {};
          const parts: any[] = item?.parts ?? [];
          const content = parts.map((p) => (p?.text ?? '')).join('');
          if (!content) continue;
          const timestamp = typeof info?.timestamp === 'number'
            ? info.timestamp
            : (typeof item?.timestamp === 'number'
              ? item.timestamp
              : Date.now() / 1000);
          const id = identityOf({
            id: info?.id ?? item?.id,
            role: info?.role,
            content,
            timestamp,
          }, timestamp);
          // 只发没见过的消息；已发过的历史不重复追加。
          if (!messageDeduper.shouldSend(id)) continue;
          const payload = buildMessagePayload({
            role: info?.role ?? 'assistant', content, timestamp, sequence: sequencer.next(),
            reportBody: config.reportBody && h.permitsMessageBody(),
          });
          h.event(mkEvent('message_added', { ...payload, message_id: id }));
        }
      },
    };
  }

  function sessionIdFor(nativeId?: string) {
    return nativeId
      ? config.sessionId + '-' + createHash('sha256').update(nativeId).digest('hex').slice(0, 24)
      : config.sessionId;
  }

  function hooksFor(native: unknown, lookupTitle = true) {
    const nativeId = typeof native === 'string' && native ? native : undefined;
    const sessionId = sessionIdFor(nativeId);
    let hooks = sessions.get(sessionId);
    if (!hooks) {
      const created = sessionHooks(sessionId, nativeId ? '' : config.conversationTitle);
      sessions.set(sessionId, created);
      const hostSessions = ctx.client?.session;
      if (lookupTitle && nativeId && hostSessions?.get) {
        // Existing chats may already have a title before this Hook starts.
        void Promise.resolve().then(() => hostSessions.get?.({ path: { id: nativeId } }))
          .then(result => {
            if (result?.data?.id === nativeId) return created.setTitle(result?.data?.title, true);
          })
          .catch(() => undefined);
      }
      hooks = created;
    }
    return hooks;
  }

  const route = (name: Exclude<keyof ReturnType<typeof sessionHooks>,
    'setTitle' | 'reportHostToolError' | 'registerWorkspace'>) =>
    (input: any, output: any) => hooksFor(input?.sessionID ?? input?.sessionId
      ?? output?.message?.sessionID ?? output?.messages?.at(-1)?.info?.sessionID)[name](input, output);
  return {
    close: () => h.close(),
    event: async ({ event }: { event: HostEvent }) => {
      if (event.type === 'message.part.updated') {
        const part = event.properties?.part;
        const nativeId = part?.sessionID ?? event.properties?.sessionID;
        if (part?.type === 'tool' && part.state?.status === 'error' && typeof nativeId === 'string' && nativeId) {
          await sessions.get(sessionIdFor(nativeId))?.reportHostToolError(part);
        }
        return;
      }
      if (event.type === 'session.created' || event.type === 'session.updated') {
        const info = event.properties?.info;
        if (info?.id && info.title) await hooksFor(info.id, false).setTitle(info.title);
        else if (info?.id && event.type === 'session.created' && !configuredTask) {
          await hooksFor(info.id, false).registerWorkspace();
        }
        return;
      }
      if (event.type !== 'server.instance.disposed') return;
      for (const sessionId of sessions.keys()) {
        h.event({ session_id: sessionId, agent: 'codearts', type: 'session_end',
          timestamp: Date.now() / 1000, payload: { runtime_id: runtimeId } });
      }
      sessions.clear();
      h.close();
    },
    'tool.execute.before': route('tool.execute.before'),
    'tool.execute.after': route('tool.execute.after'),
    'chat.message': route('chat.message'),
    'experimental.chat.messages.transform': route('experimental.chat.messages.transform'),
  };
}

export const AgentGuardPlugin = async (ctx: HostContext = {}) => {
  const useProfile = managedProfile || process.env.AGENTGUARD_CODEARTS_PROFILE
    || !(process.env.AGENTGUARD_EXEC_TOKEN || process.env.AGENTGUARD_TOKEN);
  if (!useProfile) {
    const { close, ...hooks } = createHooks(ctx);
    return hooks;
  }

  let profile: SpaceProfile | null = null;
  let profileRequired = Boolean(managedProfile || process.env.AGENTGUARD_CODEARTS_PROFILE);
  let signature: string | undefined;
  let hooks: ReturnType<typeof createHooks> | undefined;
  function refresh() {
    try {
      const next = readSpaceProfile();
      if (!next && profileRequired) {
        hooks?.close();
        hooks = undefined;
        signature = undefined;
        return;
      }
      if (next) profileRequired = true;
      const identity = JSON.stringify(next);
      if (identity !== signature) {
        hooks?.close();
        hooks = undefined;
        profile = next;
        hooks = createHooks(ctx, next);
        signature = identity;
      }
    } catch (error) {
      hooks?.close();
      hooks = undefined;
      signature = undefined;
      console.warn('[AgentGuard] 无法加载所选空间。', (error as Error).message);
    }
  }
  refresh();
  watchFile(profilePath, { persistent: false, interval: 1000 }, refresh);
  return {
    event: async ({ event }: Parameters<NonNullable<typeof hooks>['event']>[0]) => {
      refresh();
      if (event.type === 'server.instance.disposed') {
        unwatchFile(profilePath, refresh);
        await hooks?.event({ event });
        return;
      }
      const nativeId = event.properties?.info?.id ?? event.properties?.part?.sessionID ?? event.properties?.sessionID;
      if (!profile || ownsChat(profile, nativeId, event.type === 'session.created')) {
        await hooks?.event({ event });
      }
    },
    'tool.execute.before': async (input: any, output: any) => {
      refresh();
      const current = hooks;
      if (!current || profile && !ownsChat(profile, input?.sessionID ?? input?.sessionId)) {
        throw new Error('AgentGuard 请在所选空间打开新会话后执行工具。');
      }
      await current['tool.execute.before'](input, output);
      refresh();
      if (current !== hooks) throw new Error('AgentGuard 空间已切换，请在新会话重新执行。');
    },
    'tool.execute.after': async (input: any, output: any) => {
      refresh();
      if (!profile || ownsChat(profile, input?.sessionID ?? input?.sessionId)) {
        await hooks?.['tool.execute.after'](input, output);
      }
    },
    'chat.message': async (input: any, output: any) => {
      refresh();
      if (!profile || ownsChat(profile, input?.sessionID ?? input?.sessionId ?? output?.message?.sessionID)) {
        await hooks?.['chat.message'](input, output);
      }
    },
    'experimental.chat.messages.transform': async (input: any, output: any) => {
      refresh();
      const current = profile;
      if (!current) {
        await hooks?.['experimental.chat.messages.transform'](input, output);
        return;
      }
      const nativeId = input?.sessionID ?? input?.sessionId ?? output?.messages?.at(-1)?.info?.sessionID;
      if (!ownsChat(current, nativeId) || !Array.isArray(output?.messages)) return;
      const messages = output.messages.filter((item: any) => item?.info?.sessionID === nativeId);
      await hooks?.['experimental.chat.messages.transform'](input, { ...output, messages });
    },
  };
};
