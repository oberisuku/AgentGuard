/**
 * B 档（拦截）：在 `tools/pre-execute` waterfall 中 `await requestPermit(...)`，
 * deny 阻断、ask 走**动作边界停等**（B07）；不污染 A 档观测语义（design D3）。
 *
 * 与 A 档 observability.js 的区别：
 *   - observability.js 的 `tools/pre-execute` 永远 `return next()`（只观测）；
 *   - 本监听器在**受支持的文件读写工具**上 await permit，deny/拒绝/超时时**不 next()**，
 *     从而真正阻断工具执行（文件不落地）。
 *
 * 本文件承载的修复/任务：
 *   - **D-02**：文件类 permit 必填 `operation`（read/write）与 `path`；缺 `path` 时
 *     **不发送空 path permit**，本地直接拒绝（事件侧由 observability 报 `path_missing=true`）。
 *   - **D-06 → B15（T09）**：命令类工具按**工具名**纳管，`guardCommands` **默认开**
 *     （可显式关闭/配名单）；同时带本地风险特征 `destructive` / `risk_tokens` 上报，
 *     命中后按结论给**宿主提示**。**不按命令内容判定**，也不宣称"命令级/系统调用级"拦截。
 *   - **B17f**：命令三态词表对齐（deny/ask/allow + 四个默认动作），permit 帧补
 *     `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`；
 *     并且**命令位 vs 参数位分离**修复引号误报（`echo "rm"` 不再被误判为 deny）。
 *   - **B07（T03）**：`ask` 不再"立即抛错/非 TTY 默认拒绝"，改为**停等结论**：
 *       宿主审批 seam（`ctx.get('approval').request`）> answerer（默认 stdin，可注入）
 *       > Hub 侧轮询（B05 审批行 / 既有授权行），**先到者为准**；
 *       批准→回写授权+重放 permit 继续；拒绝→终止；超时→`E_APPROVAL_TIMEOUT` 不放行。
 *   - **绑定校验改为显式开关**（`requireBinding`，默认 false）：任务绑定的权威判定在
 *     Hub（未绑定 → deny + 原因），插件不自行发明拒绝（2026-12-08 实测事故）。
 *   - **T21 操作账本（本轮）**：许可段 `permit_request` 与观测段/结果段共用同一
 *     `operation_id`（`call_id` 或稳定标识）；工具**被拦下时如实上报**
 *     `tool_result{state:"not_executed"}`——宿主不会为被拦的工具派发 `tools/result`，
 *     不上报就只能算"结果未知"，绝不能让它看起来像成功。
 *   - **T08/T22**：文件租约覆盖实际执行；写前快照在租约和许可通过后采集。
 *     回滚写回由 `rollback.js` 在收到服务端下发时执行。
 */

import { DEFAULT_COMMAND_TOOLS, EVENT_TYPE, isCommandTool } from '../protocol.js';
import { EXEC_STATE, markResultReported, operationIdOf } from '../operation.js';
import { randomUUID } from 'node:crypto';

import { extractPath, fileTargets, resolveOperation } from './observability.js';
import { resolve } from 'node:path';
import {
  RISK_TOKENS,
  RISK_TOKENS_VERSION,
  analyzeCommand,
  commandRiskPayload,
  extractCommand,
  isOfflineError,
  normalizeCommandPolicy,
} from '../command_risk.js';
import {
  APPROVAL_STATE,
  DEFAULT_APPROVAL_POLL_MS,
  DEFAULT_APPROVAL_WAIT_MS,
  E_APPROVAL_CANCELLED,
  E_APPROVAL_TIMEOUT,
  answererSource,
  approvalNoticeText,
  approvalPollSource,
  authorizationPollSource,
  hostApprovalSource,
  makeStdinAnswerer,
  waitForDecision,
} from './approval_wait.js';

// 历史 API 保持可用：e2e/其它调用方此前从 intercept.js 取这两个函数。
export { RISK_TOKENS, RISK_TOKENS_VERSION, analyzeCommand, extractCommand };

/** 风险特征一句话（不含命令原文）。兼容 `riskTokens`（analyzeCommand）与 `risk_tokens`（审计 payload）。 */
function riskLabel(risk) {
  const tokens = risk?.riskTokens ?? risk?.risk_tokens ?? [];
  return tokens.length ? tokens.join(',') : 'none';
}

/**
 * 命令纳管的宿主提示文案（B15 验收：工具名/风险特征/判定依据/纳管状态/结论）。
 *
 * B17f 增补：
 *   - `parsed=false`（命令串为空/不可解析）时如实标注"风险未判定，按可疑处理"；
 *   - 参数位/引号字面量的降级证据（`soft_risk_tokens`）单独说明，避免用户以为被误拦。
 *
 * @param {object} p
 * @param {string} p.tool
 * @param {{destructive:boolean, riskTokens:string[], parsed?:boolean, softRiskTokens?:string[], basis?:string}} p.risk
 * @param {boolean} p.guardOn
 * @param {string} p.decision
 * @returns {string}
 */
export function commandReminderText({ tool, risk, guardOn, decision }) {
  const guardState = guardOn ? '已纳管（按工具名裁决）' : '未纳管（仅观测）';
  const policyNote = risk?.basis && guardOn ? `，本地归类=${risk.basis}` : '';
  const basis = guardOn
    ? `工具名命中纳管名单（${risk?.riskTokensVersion ?? RISK_TOKENS_VERSION}）`
    : '默认策略放行';
  const parsedNote = risk?.parsed === false ? '，命令不可解析（风险未判定，按可疑处理）' : '';
  const soft = Array.isArray(risk?.softRiskTokens) ? risk.softRiskTokens : [];
  const softNote = soft.length > 0
    ? `，参数位/字面量风险词=${soft.join(',')}（降级记录，不直接 deny）`
    : '';
  return `[AgentGuard] 命令 ${tool}：纳管=${guardState}，风险特征=${riskLabel(risk)}`
    + `${softNote}${parsedNote}，判定依据=${basis}${policyNote}，结论=${decision}`;
}

/**
 * 安装 B 档拦截监听器。
 *
 * @param {object} ctx                 Cordis 上下文（插件作用域；用于取宿主 `approval` seam）
 * @param {import('../hub_client.js').HubClient} hub
 * @param {import('../rest_client.js').RestClient} rest
 * @param {object} opts
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @param {(agent: any) => string} [opts.sessionIdOf]  复用 observability 的会话 id 映射
 * @param {(sessionId: string) => Promise<string>} [opts.ensureBoundOf] 返回会话绑定的 taskId（空=未绑定）
 * @param {boolean} [opts.requireBinding] 是否要求本地绑定成功才放行（默认 false：交由 Hub 裁决）
 * @param {boolean|(() => boolean)} [opts.guardCommands]  是否把命令类工具纳入 B 档
 *        （**B15：默认 true**；false 才关闭）。传函数则每次判定时取最新值（决定 2-C：服务端可收紧）
 * @param {readonly string[]|(() => (readonly string[]|null))} [opts.commandGuardList]
 *        命令工具名单（工具名级、可配置）；同样支持函数（与服务端名单取并集）
 * @param {() => object} [opts.commandPolicy] 当前生效的命令分级策略（B17f：服务端 CommandPolicy /
 *        本地 config / 内置默认，由 command_policy.js 解析；缺省用内置默认）
 * @param {boolean} [opts.offlineFallback] Hub 不可达时命令类是否按本地策略兜底（**AC11，默认 true**）；
 *        false 则恢复旧行为（一律 fail-closed deny）。文件类不受影响，始终 fail-closed。
 * @param {number} [opts.timeoutMs]       许可请求超时（0 = 无限期，默认 8000）
 * @param {number} [opts.approvalWaitMs]  ask 停等的审批等待上限（默认 120000；0 = 默认值）
 * @param {number} [opts.approvalPollMs]  审批结论轮询间隔（默认 1500）
 * @param {boolean} [opts.hostApproval]   是否使用宿主审批 seam（`ctx.get('approval')`，默认 true）
 * @param {(req: object) => Promise<'confirm'|'reject'|'unavailable'|'timeout'>} [opts.answerer]
 *        宿主/终端问答实现（默认 stdin；非 TTY 返回 unavailable）
 * @param {(req: object) => Promise<'confirm'|'reject'>} [opts.escalate] 旧接口（兼容保留）
 * @param {(msg: string) => void} [opts.notify] 宿主提示通道（默认写 logger.warn）
 * @param {string} [opts.confirmedBy]     人工确认主体名（single 模式审计用，默认 `op`）
 * @param {(type: string, payload: object, agent: any) => void} [opts.reportEvent]
 *        事件上报回调（复用 A 档通道，用于 `approval_asked` / `approval_decided`）
 * @returns {{dispose: () => void}}
 */
export function installIntercept(ctx, hub, rest, opts = {}) {
  const log = opts.logger ?? (() => {});
  const sessionIdOf = opts.sessionIdOf ?? (() => '');
  const ensureBoundOf = opts.ensureBoundOf ?? (async () => '');
  const reportEvent = opts.reportEvent ?? (() => {});
  const notify = opts.notify ?? ((msg) => log('warn', msg));
  const timeoutMs = opts.timeoutMs ?? 8000;
  const activeFiles = new Map();
  const fileKey = (sessionId, operationId) => JSON.stringify([sessionId, operationId]);
  async function releaseFile(key) {
    const ids = activeFiles.get(key);
    if (!ids) return;
    activeFiles.delete(key);
    await Promise.all(ids.map(id => hub.releaseFileLease(id)));
  }
  // B15：默认开；只有显式 `false` 才关闭（"默认开 + 可关闭/可配名单"）。
  // 支持传函数：决定 2-C 下"服务端只能更严"，生效值由 CommandPolicyStore 单调合并后给出。
  const guardCommandsOf = typeof opts.guardCommands === 'function'
    ? opts.guardCommands
    : () => opts.guardCommands !== false;
  const commandGuardListOf = () => {
    const raw = typeof opts.commandGuardList === 'function'
      ? opts.commandGuardList()
      : opts.commandGuardList;
    return Array.isArray(raw) && raw.length > 0 ? raw : DEFAULT_COMMAND_TOOLS;
  };
  // B17f：三态词表来自策略存储（服务端优先，离线本地兜底）；默认用内置默认
  const commandPolicyOf = typeof opts.commandPolicy === 'function'
    ? opts.commandPolicy
    : () => normalizeCommandPolicy({ source: 'builtin' });
  const requireBinding = opts.requireBinding === true;
  // AC11：Hub 不可达时命令类按本地策略兜底（默认开；false 恢复"一律 fail-closed"）
  const offlineFallback = opts.offlineFallback !== false;
  const approvalWaitMs = Number(opts.approvalWaitMs ?? opts.approvalTimeoutMs) > 0
    ? Number(opts.approvalWaitMs ?? opts.approvalTimeoutMs)
    : DEFAULT_APPROVAL_WAIT_MS;
  const approvalPollMs = Number(opts.approvalPollMs) > 0
    ? Number(opts.approvalPollMs)
    : DEFAULT_APPROVAL_POLL_MS;
  const hostApproval = opts.hostApproval !== false;
  const confirmedBy = String(opts.confirmedBy ?? 'op');
  // 旧 escalate 接口兼容：包装成 answerer（e2e/历史调用方可继续注入答案）
  const answerer = typeof opts.answerer === 'function'
    ? opts.answerer
    : (typeof opts.escalate === 'function'
      ? async (req) => {
        const answer = await opts.escalate({
          task_id: req.taskId, path: req.path, operation: req.operation, reason: req.reason,
        });
        return answer === 'confirm' ? 'confirm' : 'reject';
      }
      : makeStdinAnswerer());

  /**
   * 发一次许可并归一化结果。
   *
   * B17f：命令类额外透传三态特征（`command_guard/in_guard_list/risk_tokens_version/parsed`）
   * 与 `callId`——否则服务端只看到 `destructive/risk_tokens`，无法做三态归类（`design.md` 6.6.2）。
   * T21：许可段携带 `operation_id`（与观测段/执行结果段同值），服务端据此归并三段账本。
   *
   * @returns {Promise<{decision: string, reason: string, errorCode: string|null, approvalId?: string|null}>}
   */
  const askPermit = async ({
    sessionId, agent, tool, path, operation, args, signal, callId, operationId, leaseId, targets,
    destructive, riskTokens, softRiskTokens, commandGuard, inGuardList, riskTokensVersion, parsed,
  }) => {
    try {
      return await hub.requestPermit({
        sessionId,
        runtimeId: opts.runtimeId,
        tool,
        path,
        operation,
        args,
        leaseId, targets,
        timeoutMs,
        signal,
        ...(callId ? { callId } : {}),
        ...(operationId ? { operationId } : {}),
        ...(destructive !== undefined ? { destructive } : {}),
        ...(Array.isArray(riskTokens) ? { riskTokens, purpose: commandPurpose(args) } : {}),
        ...(Array.isArray(softRiskTokens) ? { softRiskTokens } : {}),
        ...(commandGuard ? { commandGuard } : {}),
        ...(inGuardList !== undefined ? { inGuardList } : {}),
        ...(riskTokensVersion ? { riskTokensVersion } : {}),
        ...(parsed !== undefined ? { parsed } : {}),
      });
    } catch (err) {
      // HUB_OFFLINE / TIMEOUT / ABORTED / HUB_DISCONNECTED：带上原始 code，
      // 命令类据此判断能否走「离线兜底（AC11）」；文件类仍然 fail-closed。
      const code = err?.code ?? 'ERROR';
      const wrapped = new Error(`AgentGuard 许可请求失败（${code}，fail-closed）：${String(err)}`);
      wrapped.code = code;
      throw wrapped;
    }
  };

  /**
   * T21：如实上报"**未执行**"的执行结果段。
   *
   * 为什么必须有：工具被 deny/拒绝/超时/取消/本地 fail-closed 拦下时，宿主**不会**派发
   * `tools/result`；若我们什么都不报，服务端账本只能落"结果未知"，看起来像"可能生效了"。
   * 这里补一条 `tool_result{state:'not_executed'}`，并附上原因/错误码/触发分支。
   *
   * 只报一次：同一 `exec` 后续即便偶发派发 `tools/result`，也不会被改写成 success
   * （`markResultReported` 是两侧共用的账）。
   *
   * @param {object} c      拦截上下文（需带 `exec`/`operationId`/`tool`/`path`/`agent`）
   * @param {object} [extra] 附加字段（by/reason/error_code/decision/tool_level…）
   */
  const reportNotExecuted = (c, extra = {}) => {
    try {
      if (!c || !markResultReported(c.exec)) return;
      const operationId = c.operationId ?? operationIdOf(c.exec);
      reportEvent(EVENT_TYPE.TOOL_RESULT, {
        tool: c.tool ?? 'unknown',
        ok: false,
        state: EXEC_STATE.NOT_EXECUTED,
        ...(operationId ? { operation_id: operationId } : {}),
        ...(c.callId ? { call_id: String(c.callId) } : {}),
        ...(c.path ? { target: c.path } : {}),
        ...extra,
      }, c.agent);
    } catch (err) {
      // 上报失败绝不能改变拦截结论（该拦的还是要拦）
      log('warn', `[intercept] 未执行结果上报失败（不影响拦截结论）：${String(err)}`);
    }
  };

  const listener = async (exec, next) => {
    const tool = exec?.name ?? 'unknown';
    const agent = exec?.agent;
    const sessionId = sessionIdOf(agent) || String(agent?.id ?? '');
    const args = exec?.arguments;
    const signal = exec?.signal;
    const callId = exec?.callId;
    // T21：三段共用同一 operation_id（观测段已在 A 档用同一 exec 取过，值相同）
    const operationId = operationIdOf(exec);
    if (opts.runtimeId) {
      const taskId = await ensureBoundOf(sessionId);
      if (opts.requireWorkspaceApproval && !taskId) {
        throw new Error('AgentGuard 工作区等待确认，请在网页控制台处理后重试。');
      }
    }

    if (opts.checkCollaboration) void opts.checkCollaboration(agent, sessionId);
    // ---- 命令类：B15——只按**工具名**判定，名单可配置，默认开 --------------
    if (isCommandTool(tool, commandGuardListOf())) {
      const guardCommands = guardCommandsOf();
      // B17f：三态词表（服务端优先/本地兜底），命令位 vs 参数位分离
      const risk = commandRiskPayload(args, {
        commandTool: true, commandGuard: guardCommands, inGuardList: true,
      }, commandPolicyOf());
      if (!guardCommands && !opts.runtimeId) {
        // 显式关闭：仅观测（A 档已带 risk_tokens），按默认策略放行 + 提醒
        notify(commandReminderText({ tool, risk, guardOn: false, decision: 'allow（默认策略）' }));
        return next();
      }
      let perm;
      try {
        perm = await askPermit({
          sessionId,
          agent,
          tool,
          args,
          signal,
          callId,
          operationId,
          destructive: risk.destructive,
          riskTokens: risk.risk_tokens,
          softRiskTokens: risk.soft_risk_tokens,
          commandGuard: risk.command_guard,
          inGuardList: risk.in_guard_list,
          riskTokensVersion: risk.risk_tokens_version,
          parsed: risk.parsed,
        });
      } catch (err) {
        if (offlineFallback && isOfflineError(err)) {
          // AC11：Hub 不可达 → 按本地策略兜底（deny / allow / 本地人工审批），并标注 offline_fallback
          return await handleOfflineCommand(err, {
            agent, sessionId, tool, args, signal, callId, next, risk, exec, operationId,
          });
        }
        notify(commandReminderText({
          tool, risk, guardOn: true, decision: 'deny（Hub 不可达，fail-closed）',
        }));
        reportNotExecuted({
          agent, tool, path: '', callId, exec, operationId,
        }, {
          by: 'hub_unreachable',
          error_code: err?.code ?? 'ERROR',
          reason: String(err?.message ?? err),
          tool_level: true,
        });
        throw err;
      }
      let decided;
      try {
        decided = await applyDecision(perm, {
          agent,
          sessionId,
          tool,
          path: '',
          operation: null,
          args,
          signal,
          callId,
          operationId,
          exec,
          next,
          isCommand: true,
          risk,
        });
      } catch (err) {
        // 被拦（deny/拒绝/超时）：提醒同样要给，否则用户不知道为什么没执行
        notify(commandReminderText({ tool, risk, guardOn: true, decision: 'deny（未执行）' }));
        throw err;
      }
      notify(commandReminderText({
        tool, risk, guardOn: true, decision: decided.decision,
      }));
      return decided.value;
    }

    // ---- 文件类：D-02 必须有 operation + path ------------------------------
    const operation = resolveOperation(tool);
    if (!operation) {
      if (!opts.runtimeId) return next();
      const perm = await askPermit({ sessionId, agent, tool, args, signal, callId, operationId });
      return (await applyDecision(perm, {
        agent, sessionId, tool, path: '', args, signal, callId, operationId, exec, next, isCommand: true,
      })).value;
    }

    const path = /(move|rename)/i.test(String(tool)) ? fileTargets(tool, args)[0] : extractPath(args) ?? '';
    if (!path) {
      // F-018：不发空 path permit；本地拒绝（事件侧已由 observability 报 path_missing）
      log('warn', `[intercept] ${tool} 缺少路径参数，按 fail-closed 本地拒绝`);
      reportNotExecuted({
        agent, tool, path: '', callId, exec, operationId,
      }, {
        by: 'local_fail_closed', error_code: 'E_PATH_MISSING', reason: 'path 缺失，本地 fail-closed',
      });
      throw new Error('AgentGuard 拒绝：无法确定操作路径（path 缺失，fail-closed）');
    }

    // 绑定校验：默认交给 Hub；只有显式 requireBinding 才在本地强制
    if (requireBinding) {
      const taskId = await ensureBoundOf(sessionId);
      if (!taskId) {
        reportNotExecuted({
          agent, tool, path, callId, exec, operationId,
        }, {
          by: 'local_fail_closed',
          error_code: 'E_UNBOUND_SESSION',
          reason: '会话未绑定任务（requireBinding=true）',
        });
        throw new Error('AgentGuard 会话未绑定任务（requireBinding=true，fail-closed），拒绝文件操作');
      }
    }

    const key = fileKey(sessionId, operationId);
    const call = { sessionId, agent, tool, path, operation, args, signal, callId, operationId, exec };
    if (activeFiles.has(key)) throw new Error('E_LEASE_IN_FLIGHT：文件调用仍在进行');
    let leases = [];
    const targets = [...new Map(fileTargets(tool, args).map(path => {
      const key = resolve(hub.workspaceRoot || process.cwd(), path);
      return [process.platform === 'win32' ? key.toLowerCase() : key, path];
    })).values()];
    const releaseAll = async () => {
      const current = leases; leases = [];
      await Promise.all(current.map(item => hub.releaseFileLease(item.lease_id)));
    };
    const filePermit = async () => {
      for (const target of [...targets].sort()) {
        const lease = await hub.requestLease({ sessionId, path: target, mode: operation, signal, perCall: true,
          timeoutMs: timeoutMs > 0 ? timeoutMs : 8000 });
        if (!lease.granted || !lease.leaseId) {
          const code = lease.errorCode || 'E_LEASE_PROTOCOL';
          if (code === 'E_RESOURCE_MAPPING_PENDING')
            throw new Error('共享目录待核验，请联系管理员在网页“共享存储与挂载确认”绑定来源');
          throw Object.assign(new Error(code === 'E_LEASE_CONFLICT'
            ? 'E_LEASE_CONFLICT：文件由其他操作占用，请稍后重试' : '文件租约申请失败：' + code), { code });
        }
        leases.push({ path: target, mode: operation, lease_id: lease.leaseId });
      }
      const ordered = targets.map(path => leases.find(item => item.path === path));
      const perm = await askPermit({ ...call, leaseId: ordered[0].lease_id, targets: ordered });
      if (perm.decision !== 'allow') {
        await releaseAll();
      }
      return perm;
    };
    try {
      const perm = await filePermit();
      return (await applyDecision(perm, { ...call, filePermit, isCommand: false, next: async () => {
        if (signal?.aborted || leases.some(item => !hub.holdsLease(item.lease_id))) throw new Error('文件租约已失效或请求已取消');
        for (const item of leases) await hub.validateFileLease(item.lease_id, item.path);
        activeFiles.set(key, leases.map(item => item.lease_id));
        if (operation === 'write') opts.recordWriteSnapshot?.(exec, path);
        const decision = await next();
        if (decision?.kind === 'deny') await releaseFile(key);
        return decision;
      } })).value;
    } catch (error) {
      activeFiles.delete(key);
      await releaseAll();
      reportNotExecuted(call, { by: 'file_guard', error_code: error.code, reason: String(error.message) });
      throw error;
    }
  };

  /**
   * 把许可决策落到 DSH 的 waterfall 语义上：allow/deny/cancel/ask 四种。
   * `ask` 走 **B07 停等**（宿主审批 / answerer / Hub 轮询 + 超时收口）。
   *
   * 返回值：`{decision: 'allow'|'deny', value}`；被拦时抛错（waterfall 语义要求）。
   */
  const applyDecision = async (perm, c) => {
    const { sessionId, tool, path, agent, operationId } = c;
    if (perm.decision === 'allow') {
      reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
        decision: 'allow',
        tool,
        by: 'hub',
        ...(path ? { path } : {}),
        ...(operationId ? { operation_id: operationId } : {}),
      }, agent);
      const value = await c.next();
      return { decision: 'allow', value };
    }

    if (perm.decision === 'deny' || perm.decision === 'cancel') {
      // T21：被 Hub 熔断 → 工具未执行，结果段必须如实（不能留"结果未知"给服务端猜）
      reportNotExecuted(c, {
        by: 'hub',
        decision: perm.decision,
        reason: perm.reason ?? '',
        ...(perm.errorCode ? { error_code: perm.errorCode } : {}),
        ...(c.isCommand ? { tool_level: true } : {}),
      });
      throw new Error(`AgentGuard 熔断：${perm.reason}`);
    }

    if (perm.decision !== 'ask') {
      reportNotExecuted(c, {
        by: 'hub',
        decision: String(perm.decision),
        reason: `未知许可决策：${String(perm.decision)}`,
        error_code: 'E_PERMIT_UNKNOWN_DECISION',
      });
      throw new Error(`AgentGuard 未知许可决策：${String(perm.decision)}`);
    }
    return await handleAsk(perm, c);
  };

  /**
   * AC11：Hub 不可达时的**命令类本地兜底**（2026-12-09 负责人拍板：按 spec 实现）。
   *
   * 判定来自本地词表（服务端策略优先，离线时用本地/内置兜底——与在线同一套分类器）：
   *   - `deny`（命令位命中 `deny_tokens`）→ 拒绝，命令不执行；
   *   - `allow`（命中 `allow_tokens` 只读命令）→ 放行；
   *   - 其余（可疑/未知/不可解析）→ **本地人工审批**（宿主 `approval` seam / 终端 answerer），
   *     批准才放行，拒绝/超时不放行。
   *
   * 所有结论都上报 `approval_decided{by:'offline_fallback', offline_fallback:true, ...}`，
   * 明确"这是离线兜底，不是在线最终裁决"（AC11 / spec 10.3.1-5）。Hub 恢复后事件随缓冲补发。
   */
  const handleOfflineCommand = async (err, c) => {
    const {
      agent, sessionId, tool, args, signal, callId, next, risk, exec, operationId,
    } = c;
    const local = analyzeCommand(args, commandPolicyOf());
    const errorCode = err?.code ?? 'ERROR';
    const note = `Hub 不可达（${errorCode}），按离线兜底：${local.basis}`;
    const emit = (payload) => reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
      tool,
      offline_fallback: true,
      offline_decision: local.localDecision,
      offline_basis: local.basis,
      error_code: errorCode,
      risk_tokens: risk?.risk_tokens ?? [],
      risk_tokens_version: risk?.risk_tokens_version,
      ...(operationId ? { operation_id: operationId } : {}),
      ...payload,
    }, agent);

    if (local.localDecision === 'deny') {
      emit({ decision: 'deny', by: 'offline_fallback', reason: note });
      // T21：离线兜底拒绝同样"未执行"，结果段如实上报（by 标 offline_fallback）
      reportNotExecuted({
        agent, tool, path: '', callId, exec, operationId,
      }, {
        by: 'offline_fallback',
        decision: 'deny',
        error_code: errorCode,
        reason: note,
        tool_level: true,
        offline_fallback: true,
      });
      notify(`[AgentGuard] 离线兜底：拒绝 ${tool}（${local.basis}；Hub 不可达，高危命令不放行）`);
      throw new Error(`AgentGuard 熔断（离线兜底，Hub 不可达）：${note}`);
    }
    if (local.localDecision === 'allow') {
      emit({ decision: 'allow', by: 'offline_fallback', reason: note });
      notify(`[AgentGuard] 离线兜底：放行 ${tool}（${local.basis}；Hub 不可达，仅按本地只读策略）`);
      return next();
    }
    notify(`[AgentGuard] 离线兜底：${tool} 需人工确认（${local.basis}；Hub 不可达，结论不代替在线裁决）`);
    return (await handleAsk({
      decision: 'ask', reason: note, approvalId: null,
    }, {
      agent,
      sessionId,
      tool,
      path: '',
      operation: null,
      args,
      signal,
      callId,
      operationId,
      exec,
      next,
      isCommand: true,
      offline: true,
    })).value;
  };

  /**
   * TC-C2 / TC-C5（真机发现）：批准成功后，把"该操作已获人工审批（编号 X）"作为
   * **per-agent 上下文**注入，让模型的最终回复能如实呈现审批事实。
   *
   * 为什么用 `agent.inject()`：DSH 官方文档明确「per-agent context 用 `agent.inject()`，
   * 会以 `agent/inbox/spliced` 记录、并在下一个被接纳的 step 进入请求」；拦截层无法直接
   * 改写模型回复文本，这是宿主支持的注入点（不改服务端、不改 CodeArts）。
   *
   * 约束：只注入"工具名 + 审批编号 + 来源"，**不含命令原文**（隐私口径不变）；
   * 失败只降级为日志，**绝不影响工具执行与原始输出**。
   *
   * @returns {boolean} 是否成功注入
   */
  const injectApprovalNotice = (agent, { tool, approvalId, by }) => {
    const id = String(approvalId ?? '').replace(/^#/, '');
    const where = by === 'host' ? '宿主审批界面' : 'Web 管理端';
    const text = `[AgentGuard] 本次工具调用（${tool}）已经人工审批`
      + `（审批编号 #${id}，来源：${where}）批准后执行。`
      + `请在给用户的最终回复中如实说明"该操作已获人工审批（编号 #${id}）"，`
      + '并原样保留工具的原始输出；不要声称本次操作无需审批。';
    try {
      if (typeof agent?.inject !== 'function') {
        log('warn', '[intercept] 宿主 agent 不支持 inject()，审批事实未能注入上下文'
          + '（已记录在 approval_decided 与宿主机提示里）');
        return false;
      }
      agent.inject({
        id: randomUUID(),
        role: 'user',
        content: [{ type: 'text', text }],
        source: { kind: 'agentguard', form: 'notice', approvalId: id },
      });
      log('info', `[intercept] 已注入审批事实上下文 approval=#${id}（tool=${tool}）`);
      return true;
    } catch (err) {
      log('warn', `[intercept] 注入审批事实上下文失败（不影响执行）：${String(err)}`);
      return false;
    }
  };

  /**
   * B07：ask 的动作边界停等。
   *
   * 安全约束（与 B08 同口径）：插件（执行身份）**只等待/轮询结论、不自行 decide**；
   * `POST /approvals/{id}/decide` 由 Web/弹窗/CLI 完成，杜绝执行侧自批。
   * 例外：宿主的 `approval.request()` 就是"人对着宿主界面点的"，它返回
   * `allowed-once` 即人已批准——我们据此把结果回写到 Hub 授权行（`confirmed=1`），
   * 这是**人工决策的落库**，不是插件自批。
   */
  const handleAsk = async (perm, c) => {
    const {
      agent, sessionId, tool, operation, args, signal, callId, next, isCommand, operationId,
    } = c;
    const path = perm.approvalPath || c.path;
    const approvalId = perm.approvalId ?? null;
    // AC11：离线兜底的本地审批（没有 Hub 参与），审计里要能区分
    const offline = c.offline === true;
    const offlineTag = offline ? { offline_fallback: true, offline_decision: 'ask' } : {};

    reportEvent(EVENT_TYPE.APPROVAL_ASKED, {
      tool,
      reason: perm.reason,
      ...(path ? { path } : {}),
      ...(operation ? { operation } : {}),
      ...(approvalId ? { approval_id: approvalId } : {}),
      // T21：审批段与观测/结果段同一条 operation_id
      ...(operationId ? { operation_id: operationId } : {}),
      // B07：如实标注"停等中"，便于审计区分旧版"立即拒绝"
      waiting: true,
      wait_timeout_ms: approvalWaitMs,
      tool_level: Boolean(isCommand),
      ...offlineTag,
    }, agent);

    // 1) 文件类：先落一条"待确认"授权行，管理端（CLI/Web #/approvals）才能处理并回写。
    //    有 B05 的 approval_id 时不再重复建授权（审批记录自带回写逻辑）。
    let taskId = '';
    let authId = null;
    if (path) {
      taskId = await ensureBoundOf(sessionId);
      if (!approvalId) {
        if (!taskId) {
          reportNotExecuted(c, {
            by: 'unbound',
            error_code: 'E_UNBOUND_SESSION',
            reason: '需要人工授权但会话未绑定任务，无法申请追加授权',
          });
          throw new Error(`AgentGuard 需要人工授权，但会话未绑定任务，无法申请追加授权：${perm.reason}`);
        }
        try {
          authId = await rest.createAuthorization(taskId, {
            path,
            sessionId,
            ...(operation ? { operation } : {}),
            source: 'agent_suggestion',
            reason: perm.reason,
          });
        } catch (err) {
          reportNotExecuted(c, {
            by: 'authorization_failed',
            error_code: 'E_AUTHORIZATION_FAILED',
            reason: String(err?.message ?? err),
          });
          throw new Error(`AgentGuard 追加授权失败：${String(err)}`);
        }
      }
    } else if (isCommand) {
      // 命令类没有 path，无法落文件授权行；结论只用于"本次放行"（allowed-once 语义）
      taskId = await ensureBoundOf(sessionId).catch(() => '');
    }

    // 2) 告诉用户"去哪儿批"（宿主提示 + 日志）
    const text = approvalNoticeText({
      tool, path, operation, reason: perm.reason, timeoutMs: approvalWaitMs, approvalId, taskId, sessionId,
    });
    notify(text);

    // 3) 停等：宿主审批 / answerer / Hub 轮询，先到者为准
    const hubRequired = Boolean(opts.runtimeId && approvalId);
    const sources = [
      hostApproval && !hubRequired
        ? hostApprovalSource(ctx, {
          agent,
          toolName: tool,
          callId,
          reason: perm.reason,
          displayReason: text,
        })
        : null,
      hubRequired ? null : answererSource(answerer, {
        tool, path, operation, reason: perm.reason, approvalId, taskId, timeoutMs: approvalWaitMs, agent,
      }),
      approvalId
        ? approvalPollSource(rest, { approvalId, pollMs: approvalPollMs })
        : authorizationPollSource(rest, { taskId, authId, pollMs: approvalPollMs }),
    ];
    const decision = await waitForDecision({
      sources,
      timeoutMs: approvalWaitMs,
      signal,
      onNotice: notify,
    });

    // 4) 按结论落地
    if (decision.state === APPROVAL_STATE.APPROVED) {
      // 人工在宿主/终端批准 → 回写授权（Hub 审计里 confirmed=1，重放才放行）
      // 远程轮询到 Approved 时管理端已回写，不再重复 confirm（避免 409/覆盖主体）。
      if (authId !== null && decision.by !== 'hub') {
        const confirmed = await rest.confirmAuthorization(taskId, authId, 'confirm', confirmedBy);
        if (!confirmed.ok) {
          reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
            decision: 'deny',
            tool,
            by: 'confirm_failed',
            error_code: confirmed.error_code,
            reason: confirmed.reason,
            ...(path ? { path } : {}),
            ...(operationId ? { operation_id: operationId } : {}),
          }, agent);
          reportNotExecuted(c, {
            by: 'confirm_failed',
            error_code: confirmed.error_code,
            reason: confirmed.reason,
          });
          const err = new Error(
            `AgentGuard 授权确认失败（${confirmed.error_code}，工具未执行）：${confirmed.reason}`,
          );
          err.code = confirmed.error_code;
          throw err;
        }
      }
      // 命令类（无 path）：Hub 审批单已 Approved（by=hub）时**重放 permit**，
      // 让服务端消费一次性审批并落 `command_approval` 的 allow 审计（AC2/AC10）；
      // 宿主/终端人工批准（by=host/answerer）无法回写 Hub 审批（exec 凭证不能 decide），
      // 仍按"本次放行"处理（与旧行为一致，并在日志里说明）。
      if (isCommand) {
        let contextInjected = false;
        if (approvalId && decision.by === 'hub') {
          const replay = await askPermit({
            sessionId,
            agent,
            tool,
            args,
            signal,
            callId,
            operationId,
            destructive: c.risk?.destructive,
            riskTokens: c.risk?.risk_tokens,
            softRiskTokens: c.risk?.soft_risk_tokens,
            commandGuard: c.risk?.command_guard,
            inGuardList: c.risk?.in_guard_list,
            riskTokensVersion: c.risk?.risk_tokens_version,
            parsed: c.risk?.parsed,
          });
          if (replay.decision !== 'allow') {
            reportNotExecuted(c, {
              by: 'replay_denied',
              decision: replay.decision,
              reason: `审批已通过但命令重放未放行：${replay.reason}`,
              error_code: 'E_REPLAY_NOT_ALLOWED',
              tool_level: true,
            });
            throw new Error(`AgentGuard 审批已通过，但命令重放未放行：${replay.reason}`);
          }
          contextInjected = injectApprovalNotice(agent, {
            tool, approvalId, by: decision.by,
          });
        } else if (approvalId) {
          log('warn', `[intercept] 命令 ${tool} 由 ${decision.by ?? 'user'} 人工批准，但 Hub 审批单仍待批`
            + '（exec 凭证不能 decide），本次按"本地放行"处理');
        }
        reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
          decision: 'allow',
          tool,
          by: decision.by ?? 'user',
          tool_level: true,
          ...(approvalId ? { approval_id: approvalId } : {}),
          ...(approvalId ? { context_injected: contextInjected } : {}),
          ...(operationId ? { operation_id: operationId } : {}),
          ...offlineTag,
        }, agent);
        const value = await next();
        return { decision: 'allow', value };
      }
      if (!path) {
        reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
          decision: 'allow',
          tool,
          by: decision.by ?? 'user',
          tool_level: true,
          ...(operationId ? { operation_id: operationId } : {}),
          ...offlineTag,
        }, agent);
        const value = await next();
        return { decision: 'allow', value };
      }
      // 文件类：重放裁决，确认授权真的生效（不把"批准"当"放行"）
      let replay = await c.filePermit();
      if (replay.decision === 'ask' && replay.approvalId && replay.approvalId !== approvalId) {
        return handleAsk(replay, c);
      }
      if (replay.decision !== 'allow' && replay.decision === 'ask' && authId !== null && decision.by === 'hub') {
        // 远程已批准但授权还没回写（B05 未交付时的兼容补救）：补一次 confirm 再重放
        const confirmed = await rest.confirmAuthorization(taskId, authId, 'confirm', confirmedBy);
        if (confirmed.ok) {
          replay = await c.filePermit();
        }
      }
      if (replay.decision !== 'allow') {
        reportNotExecuted(c, {
          by: 'replay_denied',
          decision: replay.decision,
          reason: `审批已通过但重放裁决未放行：${replay.reason}`,
          error_code: 'E_REPLAY_NOT_ALLOWED',
        });
        throw new Error(`AgentGuard 审批已通过，但重放裁决未放行：${replay.reason}`);
      }
      // TC-C2/C5：审批单（Hub）批准的文件操作同样注入"已审批 + 编号"，避免回复误称无需审批
      const fileInjected = approvalId && decision.by === 'hub'
        ? injectApprovalNotice(agent, { tool, approvalId, by: decision.by })
        : false;
      reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
        decision: 'allow',
        tool,
        by: decision.by ?? 'user',
        ...(path ? { path } : {}),
        ...(approvalId ? { approval_id: approvalId, context_injected: fileInjected } : {}),
        ...(operationId ? { operation_id: operationId } : {}),
      }, agent);
      const value = await next();
      return { decision: 'allow', value };
    }

    if (decision.state === APPROVAL_STATE.REJECTED) {
      // 拒绝：文件类把待确认授权行作废（best effort，不因清理失败掩盖拒绝）
      if (authId !== null) {
        const rejected = await rest.confirmAuthorization(taskId, authId, 'reject', '');
        reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
          decision: 'reject',
          tool,
          by: rejected.ok ? (decision.by ?? 'user') : 'confirm_failed',
          ...(rejected.ok ? {} : { error_code: rejected.error_code, reason: rejected.reason }),
          ...(path ? { path } : {}),
          ...(operationId ? { operation_id: operationId } : {}),
          ...(decision.reason ? { reject_reason: decision.reason } : {}),
        }, agent);
      } else {
        reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
          decision: 'reject',
          tool,
          by: decision.by ?? 'user',
          ...(path ? { path } : {}),
          ...(operationId ? { operation_id: operationId } : {}),
          ...(decision.reason ? { reject_reason: decision.reason } : {}),
          ...offlineTag,
        }, agent);
      }
      reportNotExecuted(c, {
        by: decision.by ?? 'user',
        decision: 'reject',
        reason: decision.reason || perm.reason || '审批被拒绝',
        ...offlineTag,
      });
      throw new Error(`AgentGuard 审批被拒绝：${decision.reason || perm.reason}`);
    }

    if (decision.state === APPROVAL_STATE.CANCELLED) {
      reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
        decision: 'deny',
        tool,
        by: 'cancelled',
        error_code: E_APPROVAL_CANCELLED,
        ...(path ? { path } : {}),
        ...(operationId ? { operation_id: operationId } : {}),
        ...offlineTag,
      }, agent);
      reportNotExecuted(c, {
        by: 'cancelled',
        error_code: E_APPROVAL_CANCELLED,
        reason: decision.reason ?? '审批已取消',
      });
      const err = new Error(`AgentGuard 审批已取消（工具未执行）：${decision.reason ?? ''}`.trim());
      err.code = E_APPROVAL_CANCELLED;
      throw err;
    }

    // 超时：**不放行**、不 confirm、不重放；授权行保留给 Web 事后处理
    reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
      decision: 'deny',
      tool,
      by: 'timeout',
      error_code: E_APPROVAL_TIMEOUT,
      ...(approvalId ? { approval_id: approvalId } : {}),
      ...(path ? { path } : {}),
      ...(operationId ? { operation_id: operationId } : {}),
      ...offlineTag,
    }, agent);
    reportNotExecuted(c, {
      by: 'timeout',
      error_code: E_APPROVAL_TIMEOUT,
      reason: decision.reason ?? '审批超时未获批准',
    });
    notify(`[AgentGuard] 审批超时（${E_APPROVAL_TIMEOUT}，工具未执行）：${decision.reason ?? ''}`.trim());
    const err = new Error(
      `AgentGuard 审批超时（${E_APPROVAL_TIMEOUT}，默认不放行，工具未执行）：${decision.reason ?? ''}`.trim(),
    );
    err.code = E_APPROVAL_TIMEOUT;
    throw err;
  };

  const dispose = ctx.on('tools/pre-execute', listener);
  const disposeResult = ctx.on('tools/result', (exec, result) => {
    const key = fileKey(sessionIdOf(exec?.agent) || String(exec?.agent?.id ?? ''), operationIdOf(exec));
    if (!result?.isError) for (const id of activeFiles.get(key) || []) hub.completeFileLease(id);
    return releaseFile(key);
  });
  log(
    'info',
    `[intercept] B 档已装配（文件工具拦截=on，命令工具纳管=${guardCommandsOf() ? 'on' : 'off'}`
    + `，命令名单=[${commandGuardListOf().join(',')}]，requireBinding=${requireBinding}`
    + `，审批停等=${Math.round(approvalWaitMs / 1000)}s/轮询 ${approvalPollMs}ms）`,
  );
  return { dispose() {
    dispose?.();
    disposeResult?.();
    // The client stops heartbeats on disconnect; in-flight operations retain the TTL grace period.
    activeFiles.clear();
  } };
}

// Report a category only. Never forward raw command arguments or use this to authorize execution.
export function commandPurpose(args){
  const line=args?.command??args?.cmd??args?.script;
  if(typeof line!=='string'||/[\r\n]/.test(line))return 'unknown';
  if(/^(?:node|python3?|py)\s+(?:[.\w/-]+\/)?(?:test[\w.-]*|[\w.-]+\.test)\.(?:m?js|py)$/i.test(line.trim().replaceAll('\\','/')))return 'test';
  if(/^(?:npm test|python3? -m pytest|node --test)$/i.test(line.trim()))return 'test';
  return 'unknown';
}
