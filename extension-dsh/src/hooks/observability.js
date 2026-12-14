/**
 * A 档（观测）：把 DSH 的运行事件订阅下来，映射成 AgentGuard §4 事件并上报 Hub。
 *
 * 这一层只做「读 + 转换 + 上报」，**不拦截、不改参数、不改结果**：
 *   - `tools/pre-execute`（waterfall）里永远 `return next()`，把决策权留给后面的人
 *     （B 档的许可、`ctx.tools.guard()` 的底线拒绝都在别的监听器里）；
 *   - `tools/result`（emit）只读，不回写；
 *   - 上报前把内容压成 SHA-256 摘要，**原文不出本机**（§4 隐私约束）。
 *
 * 本轮安全加固（T15/T16/T21/T22/T23，契约见 `design_security_hardening.md` 2.2.2-⑥）：
 *   - **T15**：`message_added` 上报「消息追加序号」`sequence`（**仅消息 +1**，非消息事件不计数），
 *     另附 `source_seq`（宿主源事件序号，**仅追溯**）与 `sequence_semantics:"message_append"`；
 *     `message_id` 去重语义不变（同一 message_id 不重复计数/重复上报）。
 *   - **T16**：`reportMessages` 是显式开关；本端把 `data_source.report_body=on/off`
 *     声明进 `hello` 与 `session_start`，并在 `message_added` 上带 `report_body`。
 *     关闭正文上报时**不发** `message_added`（不假装有数据），由服务端据声明降级。
 *   - **T21**：观测段（`tool_pre_execute`/`fs_write_intent`）、许可段（`permit_request`）、
 *     执行结果段（`tool_result`）共用同一 `operation_id`；结果段带
 *     `state=success|fail`（`not_executed` 由拦截层在"未执行"时如实上报）。
 *   - **T22**：写类工具执行**前**采集目标文件内容，随 `fs_write_intent` 带
 *     `write_intent:true + operation_id + path + content + content_digest` 上传
 *     （跨机回滚的主来源）。采集失败如实标 `snapshot_state`，**不阻断**写入。
 *   - **T23**：保证 `message_added` 消息流（含正文与序号）可被服务端用于语义判定；
 *     正文是否上报由 T16 开关决定，关闭时服务端可产出显式"未判定"。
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

import {
  EVENT_TYPE,
  READ_TOOL_RE,
  REPORT_BODY,
  SEQUENCE_SEMANTICS,
  digest,
  isCommandTool,
} from '../protocol.js';
import { EXEC_STATE, markResultReported, operationIdOf } from '../operation.js';
import { commandRiskPayload, normalizeCommandPolicy } from '../command_risk.js';
import { captureFileSnapshot } from './write_snapshot.js';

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
  // The collaboration overview has no file target. It still needs an ordinary tool permit.
  if (/^(?:mcp__agentguard_collab__)?project_overview$/i.test(name)) return null;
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

/** Both endpoints of rename/move are write targets. Missing endpoints fail closed. */
export function fileTargets(tool, args) {
  if (!/(move|rename)/i.test(String(tool))) return [extractPath(args)].filter(Boolean);
  const first = keys => keys.map(key => args?.[key]).find(value => typeof value === 'string' && value.trim());
  const source = first(['source', 'src', 'source_path', 'sourcePath', 'old_path', 'oldPath', 'from']) || extractPath(args);
  const destination = first(['destination', 'dest', 'destination_path', 'destinationPath', 'target_path',
    'targetPath', 'new_path', 'newPath', 'to', 'target']);
  if (!source || !destination) throw new Error('E_FILE_TARGETS_REQUIRED：移动或重命名必须明确源与目标');
  return [source, destination];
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
 * 归一化消息追加序号的状态容器（T15）。
 *
 * 语义：**只有真正要上报的消息**才 +1；工具观测、状态、审批等非消息事件不占用序号。
 * `ids` 用于同一条消息重复派发时的去重（与 `message_id` 一一对应，重复不发、不计数），
 * 容量有界（避免长期运行内存增长；超出后最旧的 id 被淘汰，不影响单调性）。
 *
 * @param {string} sessionKey
 * @param {string} messageId
 * @param {number} [cap]
 * @returns {number|null} 新序号；`null` = 重复消息（跳过）
 */
export function nextMessageSequence(store, sessionKey, messageId, cap = 500) {
  let state = store.get(sessionKey);
  if (!state) {
    state = { seq: 0, ids: new Set() };
    store.set(sessionKey, state);
  }
  if (state.ids.has(messageId)) return null;
  state.ids.add(messageId);
  if (state.ids.size > cap) {
    const oldest = state.ids.values().next().value;
    if (oldest !== undefined) state.ids.delete(oldest);
  }
  state.seq += 1;
  return state.seq;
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
 * @param {'on'|'off'} [opts.reportBody] T16 数据源声明值（缺省按 `reportMessages` 推断）
 * @param {string} [opts.dataSourceSource] 声明来源（config/默认，缺省 `default`）
 * @param {boolean} [opts.reportSnapshots] T22 是否采集写前文件内容快照（默认 true）
 * @param {number} [opts.snapshotMaxBytes] T22 单文件快照上限（默认 1 MiB）
 * @param {string} [opts.workspaceRoot] T22 相对路径解析根
 * @param {boolean} [opts.guardCommands] 命令纳管开关（仅用于审计标注 `command_guard`）
 * @param {readonly string[]} [opts.commandGuardList] 命令工具名单（工具名级）
 * @param {() => object} [opts.commandPolicy] 当前命令分级策略（B17f，缺省内置默认）
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @returns {{dispose: () => void, sessionIdOf: (agent: any) => string,
 *   report: (type: string, payload: object, agent?: any) => void,
 *   reportToSession: (sessionId: string, type: string, payload: object) => void,
 *   dataSource: () => {report_body: string, source: string}}}
 */
export function installObservability(ctx, hub, opts) {
  const log = opts.logger ?? (() => {});
  const baseSessionId = opts.baseSessionId;
  const enabled = opts.reportEvents !== false;
  const reportMessages = opts.reportMessages === true;
  // T16：正文上报开关的**声明值**必须与实际行为一致（不发正文就声明 off）
  const reportBody = opts.reportBody === REPORT_BODY.ON || opts.reportBody === REPORT_BODY.OFF
    ? opts.reportBody
    : (reportMessages ? REPORT_BODY.ON : REPORT_BODY.OFF);
  const dataSourceSource = String(opts.dataSourceSource ?? 'default');
  const reportSnapshots = opts.reportSnapshots !== false;
  const snapshotMaxBytes = Number.isFinite(opts.snapshotMaxBytes) && opts.snapshotMaxBytes > 0
    ? Number(opts.snapshotMaxBytes)
    : undefined;
  const workspaceRoot = typeof opts.workspaceRoot === 'string' ? opts.workspaceRoot : '';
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
  /** @type {Map<string, {seq: number, ids: Set<string>}>} 会话 → 消息追加序号状态（T15） */
  const messageSeq = new Map();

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

  /** 真正发帧的地方（所有上报都走这里，保证会话 id / runtime_id / 开关口径一致）。 */
  const send = (sessionId, type, payload) => {
    if (!enabled || opts.canReportSession?.(sessionId) === false) return;
    hub.sendEvent({
      session_id: sessionId,
      agent: 'dsh',
      type,
      timestamp: Date.now() / 1000,
      payload: { ...payload, ...(opts.runtimeId ? { runtime_id: opts.runtimeId } : {}) },
    });
  };

  /** 上报一个事件；关闭总开关或 Hub 未连接时由 HubClient 自己缓冲。 */
  const report = (type, payload, agent) => send(sessionIdOf(agent), type, payload);

  /** 上报到**指定会话**（回滚下发可能带 `session_id`，审计要落在原会话）。 */
  const reportToSession = (sessionId, type, payload) => {
    send(sessionId || baseSessionId, type, payload);
  };

  /** T16 数据源声明（hello 与 session_start 用同一个值，绝不两处不一致）。 */
  const permitsBody = opts.permitsMessageBody ?? (() => true);
  const effectiveReportBody = () => permitsBody() ? reportBody : REPORT_BODY.OFF;
  const dataSource = () => ({ report_body: effectiveReportBody(), source: dataSourceSource });

  // ---- 会话生命周期 --------------------------------------------------------

  const announceSession = (agent, source) => {
    const sessionId = sessionIdOf(agent);
    hub.registerSession(sessionId);
    report(EVENT_TYPE.SESSION_START, {
      agent_id: agent?.id ?? null,
      source: source ?? null,
      pid: process.pid,
      // T16：显式声明本端数据源策略，服务端区分"没消息"与"不上报正文"
      report_body: effectiveReportBody(),
      data_source: dataSource(),
    }, agent);
    log('info', `[observability] 会话开始 ${sessionId}（report_body=${reportBody}）`);
  };
  disposers.push(ctx.on('agent/created', ({ agent, source }) => announceSession(agent, source)));

  disposers.push(ctx.on('agent/disposed', ({ agent }) => {
    const sessionId = sessionIdOf(agent);
    report(EVENT_TYPE.SESSION_END, { agent_id: agent?.id ?? null }, agent);
    hub.unregisterSession(sessionId);
    messageSeq.delete(sessionId);
    log('info', `[observability] 会话结束 ${sessionId}`);
  }));

  disposers.push(ctx.on('agent/status', ({ agent, status }) => {
    const state = STATUS_MAP[String(status)] ?? String(status);
    report(EVENT_TYPE.AGENT_STATUS, { state }, agent);
  }));

  // ---- 工具调用 ------------------------------------------------------------

  function recordWriteSnapshot(exec, path) {
    const operationId = operationIdOf(exec);
    const snapshot = captureFileSnapshot(path, {
      workspaceRoot,
      enabled: reportSnapshots,
      maxBytes: snapshotMaxBytes,
    });
    report(EVENT_TYPE.FS_WRITE_INTENT, {
      // T22 契约字段
      write_intent: true,
      ...(operationId ? { operation_id: operationId } : {}),
      path: snapshot.path ?? path,
      path_raw: path,
      mode: 'write',
      // 快照事实（如实：captured/missing/too_large/binary/directory/unreadable/disabled）
      snapshot_state: snapshot.snapshot_state,
      file_existed: snapshot.file_existed,
      ...(snapshot.content !== undefined ? { content: snapshot.content } : {}),
      ...(snapshot.content_digest ? { content_digest: snapshot.content_digest } : {}),
      ...(snapshot.content_bytes !== undefined ? { content_bytes: snapshot.content_bytes } : {}),
      ...(snapshot.error_code ? { snapshot_error_code: snapshot.error_code } : {}),
      ...(exec?.callId ? { call_id: exec.callId } : {}),
    }, exec?.agent);
    if (snapshot.snapshot_state !== 'captured' && snapshot.snapshot_state !== 'missing') {
      log(
        'warn',
        `[observability] 写前快照未采集到内容（${snapshot.snapshot_state}`
        + `${snapshot.error_code ? `/${snapshot.error_code}` : ''}）：${path}`
        + '（不影响写入，服务端会标不可回滚）',
      );
    }
  }

  disposers.push(ctx.on('tools/pre-execute', async (exec, next) => {
    try {
      const tool = exec?.name ?? 'unknown';
      const path = extractPath(exec?.arguments);
      const operation = resolveOperation(tool);
      // T21：观测段与许可段、执行结果段共用同一个 operation_id（同一 exec 对象恒定）
      const operationId = operationIdOf(exec);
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
        // T21：三段关联线索（许可段/结果段带同一个）
        ...(operationId ? { operation_id: operationId } : {}),
        ...(operation ? { operation } : {}),
        // D-02 / F-018：受支持的文件工具缺路径时，事件必须带 path_missing=true
        ...(operation && !path ? { path_missing: true } : {}),
        // T21/T22：观测段的目标与"写意图"标记（内容快照在 fs_write_intent 帧里，
        // 这里只带指针，避免同一份内容重复上传两次）
        ...(path ? { target: path } : {}),
        ...(path && WRITE_TOOL_RE.test(String(tool)) ? { write_intent: true, path } : {}),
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

      if (!opts.snapshotAfterPermit && path && WRITE_TOOL_RE.test(String(tool))) recordWriteSnapshot(exec, path);
    } catch (err) {
      // 观测失败绝不能影响工具调用本身
      log('warn', `[observability] pre-execute 上报失败：${String(err)}`);
    }
    // 决策权交还给后续监听器（B 档 / guard）
    return next();
  }));

  disposers.push(ctx.on('tools/result', (exec, result) => {
    try {
      // T21 "不得伪造成功"：拦截层若已如实上报 not_executed，这里不能再报 success。
      if (!markResultReported(exec)) return;
      const isError = Boolean(result?.isError);
      const operationId = operationIdOf(exec);
      const path = extractPath(exec?.arguments);
      const snapshot = !isError && reportSnapshots && path && WRITE_TOOL_RE.test(String(exec?.name))
        ? captureFileSnapshot(path, { workspaceRoot, maxBytes: snapshotMaxBytes })
        : null;
      report(EVENT_TYPE.TOOL_RESULT, {
        tool: exec?.name ?? 'unknown',
        ok: !isError,
        // T21：执行结果段的状态词表（success/fail；not_executed 由拦截层上报）
        state: isError ? EXEC_STATE.FAIL : EXEC_STATE.SUCCESS,
        result_digest: digest(summarizeResult(result)),
        call_id: exec?.callId ?? null,
        ...(operationId ? { operation_id: operationId } : {}),
        ...(path ? { target: path } : {}),
        ...(snapshot?.content_digest ? { content_digest: snapshot.content_digest } : {}),
      }, exec?.agent);
    } catch (err) {
      log('warn', `[observability] tool/result 上报失败：${String(err)}`);
    }
  }));

  // ---- 上下文消息（message_added，OQ-10 / T15 / T16 / T23）------------------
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
  // Merkle 树、T23 语义判定要靠它取片段），与"只报摘要"的隐私口径相反。是否开启属于
  // 产品/答辩口径决策，因此做成显式开关 `reportMessages`（默认 false），并在这里集中实现。
  //
  // T16：关闭时**不上报** `message_added`（不假装有数据），只由 `session_start`/`hello`
  // 的 `data_source.report_body=off` 声明，服务端据此判"无数据不可验证"而非"假通过"。
  if (reportMessages) {
    disposers.push(ctx.on('session/event', (session, event) => {
      try {
        const role = MESSAGE_EVENT_ROLE[event?.type];
        if (!role || !permitsBody()) return; // 关闭正文时沿用 DSH 的无正文上报策略。
        const text = extractMessageText(event?.data, role);
        if (!text) return;
        const sessionKey = String(session?.id ?? '');
        if (opts.canReportSession?.(sessionIdOf({ id: sessionKey })) === false) return;
        const sourceSeq = Number.isFinite(Number(event?.seq)) ? Number(event.seq) : null;
        const messageId = `${sessionKey}:${sourceSeq ?? `t${Math.round(Number(event?.time) || Date.now())}`}`;
        const sequence = nextMessageSequence(messageSeq, sessionKey, messageId);
        // 同一条消息重复派发：不重复计数、不重复上报（`message_id` 去重语义不变）
        if (sequence === null) {
          log('info', `[observability] 消息重复派发已跳过（message_id=${messageId}）`);
          return;
        }
        report(EVENT_TYPE.MESSAGE_ADDED, {
          message: {
            role,
            content: text,
            timestamp: (Number(event?.time) || Date.now()) / 1000,
          },
          // 稳定 id：服务端用于追溯与去重参考（§5.2）
          message_id: messageId,
          // T15：消息追加序号（仅消息 +1）；source_seq 仅追溯、**绝不**作缺口校验依据
          sequence,
          ...(sourceSeq !== null ? { source_seq: sourceSeq } : {}),
          sequence_semantics: SEQUENCE_SEMANTICS.MESSAGE_APPEND,
          // T16/T23：这条消息带正文 → 声明与事实一致
          report_body: reportBody,
        }, { id: sessionKey });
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
      messageSeq.clear();
    },
    sessionIdOf,
    recordWriteSnapshot,
    announceSession,
    /**
     * 通用上报入口（供 B 档复用同一条通道，保证事件与观测走同一个会话 id / 缓冲）。
     * @param {string} type    EVENT_TYPE 之一
     * @param {object} payload
     * @param {any} [agent]    事件所属 agent；不传则落到本插件的基础会话
     */
    report: (type, payload, agent) => report(type, payload, agent),
    /** 指定会话上报（回滚下发带 session_id 时用）。 */
    reportToSession: (sessionId, type, payload) => reportToSession(sessionId, type, payload),
    /** 当前 T16 数据源声明（供 index.js 写进 hello 与启动日志，保证两处一致）。 */
    dataSource,
  };
}
