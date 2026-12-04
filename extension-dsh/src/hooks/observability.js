/**
 * A 档（观测）：把 DSH 的运行事件订阅下来，映射成 AgentGuard §4 事件并上报 Hub。
 *
 * 这一层只做「读 + 转换 + 上报」，**不拦截、不改参数、不改结果**：
 *   - `tools/pre-execute`（waterfall）里永远 `return next()`，把决策权留给后面的人
 *     （B 档的许可、`ctx.tools.guard()` 的底线拒绝都在别的监听器里）；
 *   - `tools/result`（emit）只读，不回写；
 *   - 上报前把内容压成 SHA-256 摘要，**原文不出本机**（§4 隐私约束）。
 *
 * 用到的 DSH 接口（依据安装包内 `@deepseek-ai/dsh-agent`、`@deepseek-ai/dsh-tools`
 * 的类型实现核对过；仍建议在有 `cordis_inspect_query` 的环境复核一次）：
 *   ctx.on('agent/created', ({agent, source}) => …)      serial
 *   ctx.on('agent/disposed', ({agent}) => …)             serial
 *   ctx.on('agent/status', ({agent, status}) => …)       emit
 *   ctx.on('tools/pre-execute', (exec, next) => …)       waterfall → {kind}
 *   ctx.on('tools/result', (exec, result) => …)          emit
 *   exec = { name, arguments, agent, callId, signal, parent }
 *   result = { content, isError, … }
 */

import { EVENT_TYPE, digest } from '../protocol.js';

/** 可能写文件的工具名特征（DSH 的写工具名不保证固定，用特征匹配 + path 参数双重判断）。 */
export const WRITE_TOOL_RE = /(write|edit|create|patch|replace|append|mkdir|remove|delete|move|rename)/i;

/** 参数里可能承载目标路径的键名（按优先级）。 */
const PATH_KEYS = ['path', 'file_path', 'filePath', 'target', 'file', 'filename'];

/**
 * agent/status 的 state 归一化表。
 * §4 约定的 `agent_status.payload.state` 只有 `turn_start` / `turn_end`；
 * 但 DSH 的 status 词表以运行时为准，未知值原样上报（服务端只当字符串存），
 * 并在 README 标注「待实测确认词表」。
 */
const STATUS_MAP = Object.freeze({
  running: 'turn_start',
  busy: 'turn_start',
  streaming: 'turn_start',
  working: 'turn_start',
  idle: 'turn_end',
  done: 'turn_end',
  finished: 'turn_end',
});

/**
 * 从工具参数里挑出目标路径（用于 fs_write_intent）。
 * @param {Record<string, unknown> | undefined} args
 * @returns {string | undefined}
 */
export function extractPath(args) {
  if (!args || typeof args !== 'object') return undefined;
  for (const key of PATH_KEYS) {
    const v = /** @type {any} */ (args)[key];
    if (typeof v === 'string' && v.length > 0) return v;
  }
  return undefined;
}

/**
 * 把工具结果压成摘要对象（再哈希）。只保留结构性信息，避免把大段内容传出去。
 * @param {{content?: unknown, isError?: boolean}} result
 */
export function summarizeResult(result) {
  const content = result?.content;
  if (Array.isArray(content)) {
    const textBytes = content.reduce(
      (n, part) => n + (typeof part?.text === 'string' ? Buffer.byteLength(part.text, 'utf8') : 0),
      0,
    );
    return { isError: Boolean(result?.isError), blocks: content.length, textBytes };
  }
  return { isError: Boolean(result?.isError), blocks: 0, textBytes: 0 };
}

/**
 * 安装 A 档观测。
 *
 * @param {object} ctx   Cordis 上下文（插件作用域）
 * @param {import('../hub_client.js').HubClient} hub
 * @param {object} opts
 * @param {string} opts.baseSessionId 本插件实例的会话前缀（`dsh-<pid>-<startTs>`）
 * @param {boolean} [opts.reportEvents] 总开关
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @returns {{dispose: () => void, sessionIdOf: (agent: any) => string}}
 */
export function installObservability(ctx, hub, opts) {
  const log = opts.logger ?? (() => {});
  const baseSessionId = opts.baseSessionId;
  const enabled = opts.reportEvents !== false;

  /** @type {Array<() => void>} */
  const disposers = [];
  /** @type {WeakMap<object, string>} agent 对象 → session_id（同一 agent 复用同一会话） */
  const sessionOf = new WeakMap();

  /**
   * 取（或分配）某 agent 的会话 id。
   *
   * 约定：`dsh-<pid>-<startTs>:<agentId>`。
   * 前缀沿用 §4 的 `dsh-<pid>-<startTs>`，后缀加真实 agent id，这样多 agent 各自
   * 独立成会话（服务端 L1 要求「一会话单调时间戳」，混用会误判）。
   */
  const sessionIdOf = (agent) => {
    if (agent && typeof agent === 'object') {
      const cached = sessionOf.get(agent);
      if (cached) return cached;
    }
    const agentId = agent?.id ?? agent?.session?.id;
    const id = agentId ? `${baseSessionId}:${agentId}` : baseSessionId;
    if (agent && typeof agent === 'object') sessionOf.set(agent, id);
    return id;
  };

  /** 上报一个事件；关闭总开关或 Hub 未连接时由 HubClient 自己缓冲。 */
  const report = (type, payload, agent) => {
    if (!enabled) return;
    hub.sendEvent({
      session_id: sessionIdOf(agent),
      agent: 'dsh',
      type,
      timestamp: Date.now() / 1000,
      payload,
    });
  };

  // ---- 会话生命周期 --------------------------------------------------------

  disposers.push(ctx.on('agent/created', ({ agent, source }) => {
    const sessionId = sessionIdOf(agent);
    hub.registerSession(sessionId);
    report(EVENT_TYPE.SESSION_START, {
      agent_id: agent?.id ?? null,
      source: source ?? null,
      pid: process.pid,
    }, agent);
    log('info', `[observability] 会话开始 ${sessionId}`);
  }));

  disposers.push(ctx.on('agent/disposed', ({ agent }) => {
    const sessionId = sessionIdOf(agent);
    report(EVENT_TYPE.SESSION_END, { agent_id: agent?.id ?? null }, agent);
    hub.unregisterSession(sessionId);
    log('info', `[observability] 会话结束 ${sessionId}`);
  }));

  disposers.push(ctx.on('agent/status', ({ agent, status }) => {
    const state = STATUS_MAP[String(status)] ?? String(status);
    report(EVENT_TYPE.AGENT_STATUS, { state }, agent);
  }));

  // ---- 工具调用 ------------------------------------------------------------

  disposers.push(ctx.on('tools/pre-execute', async (exec, next) => {
    try {
      // 只观测：报摘要，不改参，也不改决策
      report(EVENT_TYPE.TOOL_PRE_EXECUTE, {
        tool: exec?.name ?? 'unknown',
        args_digest: digest(exec?.arguments ?? null),
        call_id: exec?.callId ?? null,
      }, exec?.agent);

      // 文件写意图：工具名像写操作 + 参数里有路径 → 额外报一条 fs_write_intent
      const path = extractPath(exec?.arguments);
      if (path && WRITE_TOOL_RE.test(String(exec?.name ?? ''))) {
        report(EVENT_TYPE.FS_WRITE_INTENT, { path, mode: 'write' }, exec?.agent);
      }
    } catch (err) {
      // 观测失败绝不能影响工具调用本身
      log('warn', `[observability] pre-execute 上报失败：${String(err)}`);
    }
    // 决策权交还给后续监听器（B 档 / guard）
    return next();
  }));

  disposers.push(ctx.on('tools/result', (exec, result) => {
    try {
      report(EVENT_TYPE.TOOL_RESULT, {
        tool: exec?.name ?? 'unknown',
        ok: !result?.isError,
        result_digest: digest(summarizeResult(result)),
        call_id: exec?.callId ?? null,
      }, exec?.agent);
    } catch (err) {
      log('warn', `[observability] tool/result 上报失败：${String(err)}`);
    }
  }));

  return {
    dispose: () => {
      for (const d of disposers) {
        try {
          if (typeof d === 'function') d();
        } catch {
          /* 卸载期忽略 */
        }
      }
      disposers.length = 0;
    },
    sessionIdOf,
  };
}
