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

import { EVENT_TYPE, READ_TOOL_RE, digest, isCommandTool } from '../protocol.js';
import { commandRiskPayload, normalizeCommandPolicy } from '../command_risk.js';

/** 可能写文件的工具名特征（DSH 的写工具名不保证固定，用特征匹配 + path 参数双重判断）。 */
export const WRITE_TOOL_RE = /(write|edit|create|patch|replace|append|mkdir|remove|delete|move|rename)/i;

/**
 * 由工具名判定「受支持的文件读写操作」。
 * 命令类（`pwsh`/`bash`…）返回 null——它们不受路径裁决约束（见 §5.3 与 D-06）。
 *
 * @param {string} toolName
 * @returns {'read'|'write'|null}
 */
export function resolveOperation(toolName) {
  const name = String(toolName ?? '');
  if (READ_TOOL_RE.test(name)) return 'read';
  if (WRITE_TOOL_RE.test(name)) return 'write';
  return null;
}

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
 * 会话消息事件 → 角色映射（OQ-10）。只映射对话消息，工具结果/系统提示不冒充消息。
 */
const MESSAGE_EVENT_ROLE = Object.freeze({
  'user/message': 'user',
  'assistant/message': 'assistant',
  'system/message': 'system',
});

/**
 * 从会话消息事件里取纯文本。
 *
 * DSH 的 content 有两种形态（见 `@deepseek-ai/dsh-session` 的 `textContent`）：
 *   - 纯字符串；
 *   - 内容块数组 `[{type:'text', text:'…'}, …]`（只取 text 块）。
 * `assistant/message` 的正文在 `data.message.content`，其余在 `data.content`。
 *
 * @param {any} data   event.data
 * @param {string} role
 * @returns {string}
 */
export function extractMessageText(data, role) {
  const raw = role === 'assistant' ? data?.message?.content : data?.content;
  if (typeof raw === 'string') return raw;
  if (!Array.isArray(raw)) return '';
  return raw
    .map((part) => (typeof part === 'string' ? part : part?.type === 'text' ? String(part.text ?? '') : ''))
    .filter(Boolean)
    .join('');
}

/**
 * 安装 A 档观测。
 *
 * @param {object} ctx   Cordis 上下文（插件作用域）
 * @param {import('../hub_client.js').HubClient} hub
 * @param {object} opts
 * @param {string} opts.baseSessionId 本插件实例的会话前缀（`dsh-<pid>-<startTs>`）
 * @param {boolean} [opts.reportEvents] 总开关
 * @param {boolean} [opts.reportMessages] 是否上报 `message_added`（**默认 false**：会上报消息正文）
 * @param {boolean} [opts.guardCommands] 命令纳管开关（仅用于审计标注 `command_guard`）
 * @param {readonly string[]} [opts.commandGuardList] 命令工具名单（工具名级）
 * @param {() => object} [opts.commandPolicy] 当前命令分级策略（B17f，缺省内置默认）
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @returns {{dispose: () => void, sessionIdOf: (agent: any) => string}}
 */
export function installObservability(ctx, hub, opts) {
  const log = opts.logger ?? (() => {});
  const baseSessionId = opts.baseSessionId;
  const enabled = opts.reportEvents !== false;
  const reportMessages = opts.reportMessages === true;
  // B15（T09）：命令纳管状态必须进审计，且与拦截层同一份口径。
  // 决定 2-C：支持传函数，取 CommandPolicyStore 单调合并后的生效值（服务端只能更严）。
  const guardCommandsOf = typeof opts.guardCommands === 'function'
    ? opts.guardCommands
    : () => opts.guardCommands !== false;
  const commandGuardListOf = () => {
    const raw = typeof opts.commandGuardList === 'function'
      ? opts.commandGuardList()
      : opts.commandGuardList;
    return Array.isArray(raw) && raw.length > 0 ? raw : undefined;
  };
  // B17f：命令三态词表（服务端 CommandPolicy 优先 / 本地兜底 / 内置默认）
  const commandPolicyOf = typeof opts.commandPolicy === 'function'
    ? opts.commandPolicy
    : () => normalizeCommandPolicy({ source: 'builtin' });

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
      payload: { ...payload, ...(opts.runtimeId ? { runtime_id: opts.runtimeId } : {}) },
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
      const tool = exec?.name ?? 'unknown';
      const path = extractPath(exec?.arguments);
      const operation = resolveOperation(tool);
      // B15（T09）：命令类工具补本地风险特征（工具名级 + 风险特征级，**不含命令原文**），
      // 并标注纳管状态，满足"命令与文件同口径审计 / 已纳管 vs 未纳管"的验收。
      const commandTool = isCommandTool(tool, commandGuardListOf());
      const risk = commandTool
        ? commandRiskPayload(exec?.arguments, {
          commandTool: true,
          commandGuard: guardCommandsOf(),
          inGuardList: true,
        }, commandPolicyOf())
        : null;
      // 只观测：报摘要，不改参，也不改决策
      report(EVENT_TYPE.TOOL_PRE_EXECUTE, {
        tool,
        args_digest: digest(exec?.arguments ?? null),
        call_id: exec?.callId ?? null,
        ...(operation ? { operation } : {}),
        // D-02 / F-018：受支持的文件工具缺路径时，事件必须带 path_missing=true
        ...(operation && !path ? { path_missing: true } : {}),
        // B15 / B17f：三态特征（destructive 只表示**命令位**命中 deny）
        ...(risk ? {
          destructive: risk.destructive,
          risk_tokens: risk.risk_tokens,
          soft_risk_tokens: risk.soft_risk_tokens,
          command_guard: risk.command_guard,
          in_guard_list: risk.in_guard_list,
          risk_tokens_version: risk.risk_tokens_version,
          parsed: risk.parsed,
          command_basis: risk.command_basis,
          command_policy_source: risk.command_policy_source,
        } : {}),
      }, exec?.agent);

      // 文件写意图：工具名像写操作 + 参数里有路径 → 额外报一条 fs_write_intent
      if (path && WRITE_TOOL_RE.test(String(tool))) {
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

  // ---- 上下文消息（message_added，OQ-10）------------------------------------
  //
  // 数据源（已核对 DSH 安装包内 `@deepseek-ai/dsh-session` 的实现）：
  //   `ctx.on('session/event', (session, event) => …)` —— 每次 session.append 后派发，
  //   `event = { type, seq, time, data }`，消息类事件为：
  //     `user/message`      data = { content, source }
  //     `assistant/message` data = { message: { content } }
  //     `system/message`    data = { content }
  //   `content` 是"内容块数组"（`{type:'text', text}`）或纯字符串。
  //
  // 为什么默认关闭：`message_added` 需要上报**消息正文**（服务端 `/verify` 要靠它重放
  // Merkle 树），与"只报摘要"的隐私口径相反。是否开启属于产品/答辩口径决策，
  // 因此做成显式开关 `reportMessages`（默认 false），并在这里集中实现。
  if (reportMessages) {
    disposers.push(ctx.on('session/event', (session, event) => {
      try {
        const role = MESSAGE_EVENT_ROLE[event?.type];
        if (!role) return;
        const text = extractMessageText(event?.data, role);
        if (!text) return;
        report(EVENT_TYPE.MESSAGE_ADDED, {
          message: {
            role,
            content: text,
            timestamp: (Number(event?.time) || Date.now()) / 1000,
          },
          // 稳定 id 与序号：服务端用于追溯与去重参考（§5.2）
          message_id: `${session?.id ?? ''}:${event?.seq ?? ''}`,
          sequence: event?.seq ?? null,
        }, { id: session?.id });
      } catch (err) {
        log('warn', `[observability] session/event 上报失败：${String(err)}`);
      }
    }));
  }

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
    /**
     * 通用上报入口（供 B 档复用同一条通道，保证事件与观测走同一个会话 id / 缓冲）。
     * @param {string} type    EVENT_TYPE 之一
     * @param {object} payload
     * @param {any} [agent]    事件所属 agent；不传则落到本插件的基础会话
     */
    report: (type, payload, agent) => report(type, payload, agent),
  };
}
