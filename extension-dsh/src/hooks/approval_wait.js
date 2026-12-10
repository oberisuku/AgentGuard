/**
 * B07（T03）：ask 的**动作边界停等**——把「需要人工确认」从"立即抛错/默认拒绝"
 * 改为"挂住等结论，再按结论继续或终止"。
 *
 * 三条可并行的结论来源（**先到者为准**，对应 design.md §2.1.3(b) 的双链路）：
 *   1. **宿主审批（首选，D-2/D-13b 官方路径）**：`ctx.get('approval').request({...})`。
 *      这是 DSH 自己的审批 seam：`tools/pre-execute` 返回 `{kind:'ask'}` 时宿主也是走它；
 *      我们直接 await 它，好处是审批界面本身就是宿主的弹窗/审批面板，不需要自造 UI。
 *      outcome：`allowed-once` / `rejected` / `cancelled` / `unavailable`。
 *   2. **answerer（可注入）**：默认实现是 stdin 交互（只有 TTY 可用），e2e/无头环境注入桩。
 *   3. **Hub 侧结论轮询**：B05 审批状态机（`GET /approvals/{id}`，approval_id 由
 *      `permit_response` 带回）或既有授权行（`GET /tasks/{tid}/authorizations/{aid}`）。
 *      这样"在 Web 控制台 `#/approvals` 点批准"也能让停等继续（双链路）。
 *
 * 收口语义（B07 验收）：
 *   - 批准 → 继续（调用方先回写/复用授权，再重放 permit）；
 *   - 拒绝 → 终止并给可读原因；
 *   - 超时 → `E_APPROVAL_TIMEOUT`，**不放行**，且**不永久挂起**（宿主 seam 本身没有超时，
 *     所以我们用自己的 AbortController 中止它）；
 *   - 载体缺失 → 不默认拒绝：提示"去 Web 控制台处理"，走超时兜底。
 *
 * 执行侧**不自行 decide**：本模块只等待结论，`POST /approvals/{id}/decide` 属管理端
 * （Web/弹窗/CLI），插件不调用——杜绝"执行侧自批"。
 */

/** 审批超时（默认不放行）。 */
export const E_APPROVAL_TIMEOUT = 'E_APPROVAL_TIMEOUT';
/** 审批被取消（用户 stop / 回合取消 / 显式取消）。 */
export const E_APPROVAL_CANCELLED = 'E_APPROVAL_CANCELLED';
/** 弹窗载体不可用（转兜底；不是最终结论）。 */
export const E_APPROVAL_UI_UNAVAILABLE = 'E_APPROVAL_UI_UNAVAILABLE';
/** 审批等待本身出错（网络/宿主异常）。 */
export const E_APPROVAL_FAILED = 'E_APPROVAL_FAILED';

/** 默认审批等待上限：与 design.md §B08 的 ~120s 对齐。 */
export const DEFAULT_APPROVAL_WAIT_MS = 120_000;
/** 默认轮询间隔（B05 契约建议 ~1500ms）。 */
export const DEFAULT_APPROVAL_POLL_MS = 1_500;

/** 归一化结论。 */
export const APPROVAL_STATE = Object.freeze({
  APPROVED: 'approved',
  REJECTED: 'rejected',
  TIMEOUT: 'timeout',
  CANCELLED: 'cancelled',
  UNAVAILABLE: 'unavailable',
});

/**
 * 组合多个 AbortSignal（Node <20.3 没有 AbortSignal.any 时手写）。
 * @param {Array<AbortSignal | undefined | null>} signals
 * @returns {{signal: AbortSignal, dispose: () => void}}
 */
export function linkSignals(signals) {
  const list = signals.filter((s) => s && typeof s.addEventListener === 'function');
  if (list.length === 0) {
    const ctrl = new AbortController();
    return { signal: ctrl.signal, dispose: () => {} };
  }
  if (list.length === 1) return { signal: list[0], dispose: () => {} };
  if (typeof AbortSignal.any === 'function') {
    return { signal: AbortSignal.any(list), dispose: () => {} };
  }
  const ctrl = new AbortController();
  const bound = [];
  for (const s of list) {
    const onAbort = () => ctrl.abort(s.reason);
    if (s.aborted) ctrl.abort(s.reason);
    else {
      s.addEventListener('abort', onAbort, { once: true });
      bound.push([s, onAbort]);
    }
  }
  return {
    signal: ctrl.signal,
    dispose: () => {
      for (const [s, fn] of bound) s.removeEventListener('abort', fn);
      bound.length = 0;
    },
  };
}

/** 可被 signal 提前唤醒的 sleep。 */
function sleep(ms, signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve();
      return;
    }
    let timer = null;
    const done = () => {
      if (timer) clearTimeout(timer);
      signal?.removeEventListener('abort', done);
      resolve();
    };
    timer = setTimeout(done, Math.max(0, ms));
    signal?.addEventListener('abort', done, { once: true });
  });
}

/**
 * 给用户看的一句话摘要（宿主提示/日志/Web 引导共用）。
 *
 * @param {object} p
 * @param {string} p.tool
 * @param {string} [p.path]
 * @param {string|null} [p.operation]
 * @param {string} [p.reason]
 * @param {number} p.timeoutMs
 * @param {string} [p.approvalId]
 * @param {string} [p.taskId]
 * @returns {string}
 */
export function approvalNoticeText({ tool, path, operation, reason, timeoutMs, approvalId, taskId, sessionId }) {
  const parts = [`工具=${tool}`];
  if (path) parts.push(`目标=${path}`);
  if (operation) parts.push(`操作=${operation}`);
  if (taskId) parts.push(`任务=${taskId}`);
  if (sessionId) parts.push(`会话 ID=${sessionId}`);
  if (approvalId) parts.push(`审批=${approvalId}`);
  if (reason) parts.push(`原因=${reason}`);
  const secs = Math.round((Number(timeoutMs) || 0) / 1000);
  return `[AgentGuard] 待审批：${parts.join('，')}`
    + `——请在 DSH 审批弹窗批准/拒绝，或到 Web 控制台 #/approvals 处理；`
    + `超时 ${secs}s 未处理将按 ${E_APPROVAL_TIMEOUT} 收口（不放行）。`;
}

/**
 * 宿主审批来源：`ctx.get('approval')`（DSH 的 ApprovalService seam）。
 *
 * 注意：该 seam **自身没有超时**，只受 signal 中止；调用方必须把带超时的
 * signal 传进来（waitForDecision 已统一处理）。
 *
 * @param {object} ctx Cordis 上下文
 * @param {object} req `{agent, toolName, callId, reason, displayReason, signal}`
 * @returns {{name: string, available: boolean, wait: (o: object) => Promise<object|null>} | null}
 */
export function hostApprovalSource(ctx, req) {
  if (!ctx || typeof ctx.get !== 'function') return null;
  let approval;
  try {
    approval = ctx.get('approval');
  } catch {
    return null;
  }
  if (!approval || typeof approval.request !== 'function') return null;
  const hasAgent = Boolean(req?.agent);
  return {
    name: 'host',
    available: hasAgent,
    async wait({ signal }) {
      // 无 agent 时宿主会降级 deny（没有可路由的会话）；我们不使用这条降级，交给别的来源
      if (!hasAgent) return null;
      let outcome;
      try {
        outcome = await approval.request({
          agent: req.agent,
          toolName: req.toolName,
          ...(req.callId !== undefined ? { callId: req.callId } : {}),
          ...(req.reason !== undefined ? { reason: req.reason } : {}),
          ...(req.displayReason !== undefined ? { displayReason: req.displayReason } : {}),
          ...(signal ? { signal } : {}),
        });
      } catch (err) {
        // seam 抛错（回合已结束/服务卸载）：交给其它来源兜底，不在这里判死
        return { state: APPROVAL_STATE.UNAVAILABLE, by: 'host', reason: String(err?.message ?? err) };
      }
      switch (outcome) {
        case 'allowed-once':
          return { state: APPROVAL_STATE.APPROVED, by: 'host' };
        case 'rejected':
          return { state: APPROVAL_STATE.REJECTED, by: 'host', reason: '用户在宿主审批中拒绝' };
        case 'cancelled':
          return { state: APPROVAL_STATE.CANCELLED, by: 'host', reason: '宿主审批被取消' };
        case 'unavailable':
          return { state: APPROVAL_STATE.UNAVAILABLE, by: 'host', reason: '宿主无可用审批通道' };
        default:
          return { state: APPROVAL_STATE.UNAVAILABLE, by: 'host', reason: `未知审批结论：${String(outcome)}` };
      }
    },
  };
}

/**
 * answerer 来源：把可注入的问答函数适配成审批来源。
 * 返回值约定：`'confirm' | 'reject' | 'timeout' | 'unavailable'`。
 *
 * @param {(req: object) => Promise<string>} answerer
 * @param {object} req
 */
export function answererSource(answerer, req) {
  if (typeof answerer !== 'function') return null;
  return {
    name: 'answerer',
    async wait({ signal }) {
      let out;
      try {
        out = await answerer({ ...req, signal });
      } catch (err) {
        return { state: APPROVAL_STATE.UNAVAILABLE, by: 'answerer', reason: String(err?.message ?? err) };
      }
      // 调用已被取消：交给统一的取消收口，别把"中止"记成"用户拒绝"
      if (signal?.aborted) return null;
      if (out === 'confirm') return { state: APPROVAL_STATE.APPROVED, by: 'answerer' };
      if (out === 'reject') return { state: APPROVAL_STATE.REJECTED, by: 'answerer', reason: '用户拒绝本次操作' };
      if (out === 'timeout') return { state: APPROVAL_STATE.TIMEOUT, by: 'answerer', reason: '等待输入超时' };
      return null; // unavailable / 未知 → 交给其它来源
    },
  };
}

/**
 * 既有授权行的轮询来源（**无需 B05**，e2e/真机今天就能用）：
 * `GET /tasks/{tid}/authorizations/{aid}` → `confirmed=1` 即"已批准"，
 * 行不存在（被 reject 删除）= "已拒绝"。
 *
 * 强关联：按 **auth_id 精确匹配**，不会把"同会话另一个待审批"的结论错配到本操作。
 *
 * @param {object} rest RestClient（或测试桩）
 * @param {{taskId: string, authId: number|string, pollMs?: number}} p
 */
export function authorizationPollSource(rest, { taskId, authId, pollMs }) {
  if (!rest || typeof rest.getAuthorizationState !== 'function' || !taskId || authId === undefined || authId === null) {
    return null;
  }
  return {
    name: 'hub-poll',
    async wait({ signal, deadline }) {
      for (;;) {
        const state = await rest.getAuthorizationState(taskId, authId);
        if (state?.ok && state.found === false) {
          return { state: APPROVAL_STATE.REJECTED, by: 'hub', reason: '授权已被拒绝/取消（记录不存在）' };
        }
        if (state?.ok && state.found && (state.confirmed === true || state.confirmed === 1)) {
          return { state: APPROVAL_STATE.APPROVED, by: 'hub' };
        }
        if (state && state.ok === false && state.error_code !== 'E_NETWORK') {
          // 端点缺失/无权限（B05 前、split 执行凭证）：本来源不参与，别再空转
          return null;
        }
        // E_NETWORK（Hub 断开/重启）：**保留请求继续轮询**，重连后仍能拿到结论；
        // 到 deadline 由外层超时收口（不因一次断线就判死）。
        if (signal?.aborted || Date.now() >= deadline) return null;
        await sleep(Number(pollMs) > 0 ? Number(pollMs) : DEFAULT_APPROVAL_POLL_MS, signal);
      }
    },
  };
}

/**
 * B05 审批状态机轮询来源：`GET /approvals/{id}`。
 * 状态词表按 design.md 的五态：Waiting / Approved / Rejected / Cancelled / Expired。
 *
 * @param {object} rest
 * @param {{approvalId: string, pollMs?: number}} p
 */
export function approvalPollSource(rest, { approvalId, pollMs }) {
  if (!rest || typeof rest.getApproval !== 'function' || !approvalId) return null;
  return {
    name: 'hub-poll',
    async wait({ signal, deadline }) {
      for (;;) {
        const res = await rest.getApproval(approvalId);
        const state = String(res?.state ?? res?.item?.state ?? '');
        if (res?.ok === false && res?.error_code === 'E_NOT_FOUND') {
          return { state: APPROVAL_STATE.REJECTED, by: 'hub', reason: '审批请求不存在（已取消/已过期/已被清理）' };
        }
        if (state === 'Approved') return { state: APPROVAL_STATE.APPROVED, by: 'hub' };
        if (state === 'Rejected') return { state: APPROVAL_STATE.REJECTED, by: 'hub', reason: '审批被拒绝' };
        if (state === 'Cancelled') return { state: APPROVAL_STATE.CANCELLED, by: 'hub', reason: '审批被取消' };
        if (state === 'Expired') return { state: APPROVAL_STATE.TIMEOUT, by: 'hub', reason: '审批已过期' };
        // E_NETWORK：Hub 断开/重启 → 继续轮询等重连；其它失败（无权限/未知端点）放弃本来源
        if (res && res.ok === false && res.error_code !== 'E_NETWORK') return null;
        if (signal?.aborted || Date.now() >= deadline) return null;
        await sleep(Number(pollMs) > 0 ? Number(pollMs) : DEFAULT_APPROVAL_POLL_MS, signal);
      }
    },
  };
}

/**
 * 停等主函数：并行跑所有来源，**先到者为准**，超时/取消统一收口。
 *
 * @param {object} p
 * @param {Array<object|null>} p.sources 来源列表（见上方各 *Source）
 * @param {number} p.timeoutMs           审批等待上限（0 = 用默认；负数 = 立即超时）
 * @param {AbortSignal} [p.signal]       调用方 signal（工具取消/回合中止）
 * @param {(msg: string) => void} [p.onNotice]
 * @returns {Promise<{state: string, by: string, reason?: string, errorCode?: string}>}
 */
export async function waitForDecision({ sources = [], timeoutMs, signal, onNotice }) {
  const waitMs = Number.isFinite(Number(timeoutMs)) && Number(timeoutMs) !== 0
    ? Math.max(0, Number(timeoutMs))
    : DEFAULT_APPROVAL_WAIT_MS;
  const deadline = Date.now() + waitMs;
  const ctrl = new AbortController();
  const linked = linkSignals([signal, ctrl.signal]);
  const timers = [];
  const listeners = [];

  const waiters = [];
  for (const src of sources) {
    if (!src || typeof src.wait !== 'function') continue;
    try {
      const p = src.wait({ signal: linked.signal, deadline, timeoutMs: waitMs });
      if (p && typeof p.then === 'function') {
        waiters.push(p.then((r) => (r ? { by: src.name, ...r } : null)));
      }
    } catch {
      /* 单个来源装配失败不影响其它来源 */
    }
  }

  /** 永不结算的占位（用于"来源其实不可用"→ 不参与竞争）。 */
  const never = new Promise(() => {});
  const competitors = waiters.map((p) => p.then((r) => (r ? r : never)));

  // 所有可参与的来源都自报"不可用"时：给一条"去 Web 控制台"的提示，
  // 但**不立即拒绝**——继续等超时兜底（design.md：载体缺失不默认拒绝）。
  let channelsUnavailable = false;
  if (waiters.length > 0) {
    Promise.all(waiters.map((p) => p.then((r) => !r))).then((flags) => {
      if (flags.every(Boolean)) {
        channelsUnavailable = true;
        onNotice?.(`[AgentGuard] 审批通道不可用（宿主审批/终端交互均不可用，${E_APPROVAL_UI_UNAVAILABLE}）：`
          + '已转待审批入口，请到 Web 控制台 #/approvals 处理（超时仍按不放行收口）。');
      }
    }).catch(() => {});
  }

  const timeoutPromise = new Promise((resolve) => {
    const t = setTimeout(() => resolve({
      state: APPROVAL_STATE.TIMEOUT,
      by: 'timeout',
      reason: `审批超时未获批准（${Math.round(waitMs / 1000)}s，默认不放行）`,
      errorCode: E_APPROVAL_TIMEOUT,
    }), waitMs);
    timers.push(t);
  });

  const cancelPromise = new Promise((resolve) => {
    if (signal?.aborted) {
      resolve({
        state: APPROVAL_STATE.CANCELLED, by: 'signal', reason: '工具调用已取消', errorCode: E_APPROVAL_CANCELLED,
      });
      return;
    }
    if (!signal) return;
    const onAbort = () => resolve({
      state: APPROVAL_STATE.CANCELLED, by: 'signal', reason: '工具调用已取消', errorCode: E_APPROVAL_CANCELLED,
    });
    signal.addEventListener('abort', onAbort, { once: true });
    listeners.push([signal, onAbort]);
  });

  if (waiters.length === 0) {
    // 载体缺失：不立即拒绝，按设计走"提示 + 超时兜底"
    channelsUnavailable = true;
    onNotice?.(`[AgentGuard] 审批入口不可用（无宿主审批/answerer/轮询通道），`
      + `已转待审批入口：请到 Web 控制台 #/approvals 处理（${E_APPROVAL_UI_UNAVAILABLE}）。`);
  }

  let result;
  try {
    result = await Promise.race([...competitors, timeoutPromise, cancelPromise]);
  } finally {
    // 结束其它来源：中止轮询/宿主等待，避免"批准后弹窗还挂着"
    try {
      ctrl.abort(new Error('approval decision settled'));
    } catch {
      /* 忽略 */
    }
    for (const t of timers.splice(0)) clearTimeout(t);
    for (const [s, fn] of listeners.splice(0)) s.removeEventListener('abort', fn);
    linked.dispose();
  }

  // 宿主/answerer 可能报"通道不可用"：它不是结论，等超时收口（不默认拒绝）
  if (result?.state === APPROVAL_STATE.UNAVAILABLE) {
    onNotice?.(`[AgentGuard] 审批通道暂不可用（${result.reason ?? 'unknown'}，${E_APPROVAL_UI_UNAVAILABLE}），`
      + '已转待审批入口：请到 Web 控制台 #/approvals 处理并等待结论。');
    return {
      state: APPROVAL_STATE.TIMEOUT,
      by: result.by ?? 'timeout',
      reason: `审批通道不可用，超时收口（${E_APPROVAL_TIMEOUT}，默认不放行）`,
      errorCode: E_APPROVAL_TIMEOUT,
      uiUnavailable: true,
    };
  }
  if (result?.state === APPROVAL_STATE.TIMEOUT && channelsUnavailable) {
    return { ...result, uiUnavailable: true };
  }
  return result;
}

/**
 * 默认 answerer：stdin 交互（**只有 TTY 可用**；非 TTY 返回 `unavailable`，
 * 由宿主审批/Web 轮询接管，不再像旧版那样直接 fail-closed 拒绝）。
 *
 * @param {object} p
 * @param {number} [p.timeoutMs]
 * @param {string} [p.promptText]
 * @param {{stdin?: any, stderr?: any}} [p.io] 便于单测注入
 * @returns {(req: object) => Promise<string>}
 */
export function makeStdinAnswerer(p = {}) {
  const io = p.io ?? {};
  const stdin = io.stdin ?? process.stdin;
  const stderr = io.stderr ?? process.stderr;
  return async (req) => {
    if (!stdin || stdin.isTTY !== true) return 'unavailable';
    const text = p.promptText
      ? p.promptText(req)
      : `${approvalNoticeText(req)}\n确认放行？(y/n): `;
    stderr?.write?.(text);
    const answer = await new Promise((resolve) => {
      let buf = '';
      const finish = (value) => {
        stdin.removeListener('data', onData);
        stdin.removeListener('end', finishEmpty);
        stdin.removeListener('error', finishEmpty);
        req?.signal?.removeEventListener?.('abort', finishEmpty);
        resolve(value);
      };
      const finishEmpty = () => finish('');
      const onData = (chunk) => {
        buf += String(chunk);
        const idx = buf.indexOf('\n');
        if (idx >= 0) finish(buf.slice(0, idx).replace(/\r$/, ''));
      };
      stdin.setEncoding?.('utf8');
      stdin.resume?.();
      stdin.on('data', onData);
      stdin.on('end', finishEmpty);
      stdin.on('error', finishEmpty);
      req?.signal?.addEventListener?.('abort', finishEmpty, { once: true });
    });
    return String(answer).trim().toLowerCase().startsWith('y') ? 'confirm' : 'reject';
  };
}
