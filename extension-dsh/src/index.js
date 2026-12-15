/**
 * AgentGuard DSH 插件入口。
 *
 * 职责：把 Hub 客户端（传输）与 A 档观测（事件映射）装配进 DSH 的 Cordis 生命周期。
 * 它**不做**任何安全判定：判定在 Hub 的规则引擎；本插件只负责「如实观测」与
 * 「如实执行/回执 Hub 的指令」。（B 档许可、C 档暂停分别在阶段 2、3 接入本文件。）
 *
 * 交付形态（见 COLLAB_LOG 中 dsh 答复 OQ-1）：
 *   - 本包是一个 **DSH bundle**：`package.json` 的 `dsh.bundle.patch` 指向
 *     `cordis.patch.yml`，安装由 `plugin_manager` 的 `install_bundle`（target =
 *     本目录绝对路径）完成；**不要**手改 profile 的 package.json/cordis.patch.yml。
 *   - Host 插件入口导出二选一：`apply(ctx, config)`（本文件）或 service class。
 *     本插件选函数形式，且不导出 `Config`（避免依赖 `@deepseek-ai/schemastery`），
 *     配置校验在 normalizeConfig() 里手写。
 *
 * 工程形态说明：DSH 官方文档明确「Host-only bundle 无需依赖 / 构建工具」，
 * 且本机无 tsc、npm registry 不可达，故**采用纯 JS ESM + JSDoc 类型注释、零构建**。
 * 详见 COLLAB_LOG 的 dsh · 变更 记录。
 */

import os from 'node:os';
import { resolve } from 'node:path';
import { readFileSync, realpathSync } from 'node:fs';
import { randomUUID, createHash } from 'node:crypto';
import { collaborationNotifier, watchCollaboration } from './collaboration.js';

const runtimeId = randomUUID();

import { HubClient } from './hub_client.js';
import { installObservability } from './hooks/observability.js';
import { installIntercept } from './hooks/intercept.js';
import { installRollback } from './hooks/rollback.js';
import { DEFAULT_SNAPSHOT_MAX_BYTES } from './hooks/write_snapshot.js';
import { RestClient, normalizeRestBase, restBaseUrlFromWs } from './rest_client.js';
import {
  DATA_SOURCE_SOURCE,
  DEFAULT_COMMAND_TOOLS,
  REPORT_BODY,
  detectClientOs,
  normalizeClientOs,
} from './protocol.js';
import { CommandPolicyStore } from './command_policy.js';
import { RISK_TOKENS_VERSION } from './command_risk.js';

/** 插件在 hello 里声明的版本，同时用于日志排查。
 *  0.3.0：B17f（命令三态词表对齐 + permit 帧三态字段 + 引号/参数位误报修复）。
 *  0.3.1：AC11 离线兜底 + AC2/AC10 命令级审批重放 + TC-C2/C5 审批事实注入（agent.inject）。
 *  0.4.0：安全加固上报侧——T15 消息追加序号、T16 数据源声明、T21 三段 operation_id +
 *         执行结果 state、T22 写前快照上传 + 回滚内容写回、T23 消息流保障。 */
const PLUGIN_VERSION = '0.4.1';

/**
 * 可选服务：`tools` 服务提供 `tools/pre-execute` / `tools/result` 事件。
 * 声明 inject 让插件在没有该服务的组合里保持未激活，而不是激活后抛错。
 */
export const inject = ['tools'];

/**
 * 归一化 + 校验配置（手写而非 schemastery，理由见文件头）。
 *
 * 新增（R-1 / D-01、D-06、B07、B15）：
 *   - `clientOs`：`windows`|`posix`；缺省按**真实平台**推断，绝不写死 posix
 *   - `workspaceRoot`：本次工作区根；缺省按宿主 cwd
 *   - `host`：宿主标识；缺省 `os.hostname()`
 *   - `guardCommands`：命令类工具是否纳入 B 档（**B15 起默认 true**，显式 false 才关闭）
 *   - `requireBinding`：是否要求本地绑定成功才放行（默认 false，权威判定在 Hub）
 *   - `permitTimeoutMs`：许可缺省超时；0 = 无限期
 *   - `approvalWaitMs`：ask 停等的审批等待上限（B07，默认 120000；超时按 E_APPROVAL_TIMEOUT）
 *   - `approvalPollMs`：审批结论轮询间隔（默认 1500）
 *   - `hostApproval`：是否用宿主审批 seam（`ctx.get('approval')`，默认 true）
 *   - `confirmedBy`：人工批准回写授权行时的确认主体名（single 模式审计用，默认 `op`）
 *
 * 本轮安全加固新增（T16/T22）：
 *   - `reportMessages`：**显式开关**（默认 false）。开启才上报 `message_added` 正文；
 *     关闭时如实向服务端声明 `report_body=off`（T16 诚实降级，不假通过）。
 *   - `reportSnapshots`：写类工具执行前是否采集文件内容快照并上传（T22，默认 **true**；
 *     关闭则服务端无法回滚，插件会如实标 `snapshot_state=disabled`）。
 *   - `snapshotMaxBytes`：单文件快照/写回上限（默认 1 MiB；超限如实标 `too_large`，不截断）。
 *   - `rollbackRestore`：是否接受服务端下发的回滚写回指令（默认 true；false → 回
 *     能力不支持，**不改动任何文件**）。
 *   - `rollbackRequireTrigger`：回滚下发是否必须带用户触发主体 `triggered_by`
 *     （默认 **true**；契约 `POST /rollback` 本就有该字段，缺它一律拒绝执行）。
 *
 * @param {Record<string, unknown> | undefined} raw
 */
export function normalizeConfig(raw) {
  const cfg = raw ?? {};
  const profile = process.env.AGENTGUARD_DSH_PROFILE
    ? JSON.parse(readFileSync(process.env.AGENTGUARD_DSH_PROFILE,'utf8')) : null;
  const hubUrl = String(process.env.AGENTGUARD_DSH_WS?.trim()
    || (cfg.hubUrl ?? 'ws://127.0.0.1:8080/ws/agent'));
  if (!/^wss?:\/\//.test(hubUrl)) {
    throw new TypeError(`AgentGuard: hubUrl 必须是 ws:// 或 wss:// 开头，收到 ${hubUrl}`);
  }
  if (profile && (!profile.token || typeof profile.token !== 'string'
      || !/^https:\/\//.test(profile.origin) && !/^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(profile.origin)
      || new URL(profile.origin).origin !== profile.origin
      || hubUrl !== 'ws'+profile.origin.slice(4)+'/ws/agent'
      || process.env.AGENTGUARD_HTTP !== profile.origin)) {
    throw new TypeError('AgentGuard: DSH 接入配置与服务地址不一致');
  }
  // 助手按项目同时指定连接配置和根目录，避免沿用上次安装时固定的目录。
  const launchRoot = process.env.AGENTGUARD_WORKSPACE?.trim() || undefined;
  if (profile) {
    if (!launchRoot) throw new TypeError('DSH 缺少项目路径，请使用助手选 2 启动');
    const root = realpathSync.native(launchRoot);
    const key = process.platform === 'win32' ? root.toLowerCase() : root;
    const id = createHash('sha256').update(key).digest('hex').slice(0,20);
    const expected = resolve(os.homedir(), '.agentguard', 'projects', id, 'profile.json');
    if (realpathSync.native(process.env.AGENTGUARD_DSH_PROFILE) !== expected) {
      throw new TypeError('DSH 项目与空间配置不匹配，请完全退出后使用助手选 2 启动');
    }
  }
  const num = (v, fallback) => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : fallback;
  };
  const timeout = (v, fallback) => {
    if (v === undefined || v === null) return fallback;
    const n = Number(v);
    return Number.isFinite(n) && n >= 0 ? n : fallback;
  };
  /** 取第一个存在的数组配置（snake_case 与 camelCase 都接受）。 */
  const tokenList = (...names) => {
    for (const n of names) {
      const v = cfg[n];
      if (Array.isArray(v)) return v.map((x) => String(x));
    }
    return undefined;
  };
  /** 取第一个存在的字符串配置（snake_case 与 camelCase 都接受）。 */
  const stringOf = (...names) => {
    for (const n of names) {
      const v = cfg[n];
      if (typeof v === 'string' && v.trim()) return v.trim();
    }
    return undefined;
  };
  return {
    hubUrl,
    // token 优先取配置，其次环境变量，最后 demo 默认值（生产务必换）
    token: String(profile?.token ?? cfg.token ?? process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me'),
    agentName: String(cfg.agentName ?? 'dsh'),
    heartbeatMs: num(cfg.heartbeatMs, 10_000),
    reconnectMinMs: num(cfg.reconnectMinMs, 1_000),
    reconnectMaxMs: num(cfg.reconnectMaxMs, 30_000),
    maxBuffer: num(cfg.maxBuffer, 500),
    reportEvents: cfg.reportEvents !== false,
    // OQ-10 / T16：是否上报 message_added（**会上报消息正文**）。
    // 默认关闭（隐私优先）；开启/关闭都必须**显式声明**给服务端 `report_body=on/off`。
    reportMessages: cfg.reportMessages === true,
    // T16：声明来源（配置里显式给了 reportMessages 就是 config，否则缺省值 default）
    reportBodySource: Object.prototype.hasOwnProperty.call(cfg, 'reportMessages')
      ? DATA_SOURCE_SOURCE.CONFIG
      : DATA_SOURCE_SOURCE.DEFAULT,
    // T22：写前快照（默认开；关掉则回滚不可用，插件如实标 disabled）
    reportSnapshots: cfg.reportSnapshots !== false,
    snapshotMaxBytes: num(cfg.snapshotMaxBytes, DEFAULT_SNAPSHOT_MAX_BYTES),
    // T22：回滚写回（默认开；只响应服务端 rollback* 指令）
    rollbackRestore: cfg.rollbackRestore !== false,
    rollbackRequireTrigger: cfg.rollbackRequireTrigger !== false,
    taskId: String(process.env.AGENTGUARD_DSH_TASK?.trim() || (cfg.taskId ?? '')),
    workspaceRegistration: process.env.AGENTGUARD_DSH_MODE === 'spaces' || cfg.workspaceRegistration === true,
    // D-01：路径上下文身份（真实宿主/配置，不许写死）
    clientOs: normalizeClientOs(cfg.clientOs),
    workspaceRoot: String((profile ? launchRoot : undefined) ?? cfg.workspaceRoot ?? launchRoot ?? process.cwd()),
    host: String(cfg.host ?? `${os.hostname()}-dsh`),
    // B15（T09）：命令纳管**默认开**（用户已拍板）；显式 false 才关闭
    guardCommands: cfg.guardCommands !== false,
    // D-6 裁决 A2：命令工具按**工具名**判定，名单可配置（默认见 protocol.js）
    commandGuardList: Array.isArray(cfg.commandGuardList) && cfg.commandGuardList.length > 0
      ? cfg.commandGuardList.map((x) => String(x))
      : DEFAULT_COMMAND_TOOLS,
    requireBinding: cfg.requireBinding === true,
    // AC11：Hub 不可达时命令类按本地策略兜底（默认开；显式 false 恢复"一律 fail-closed"）
    offlineFallback: cfg.offlineFallback !== false,
    // B17f：命令三态分级策略的**本地兜底配置**（字段与 spec 10.4.2 同名同义；
    // 在线时以服务端 CommandPolicy 为准，本地只在服务端不可达/未实现时生效）
    commandPolicyLocal: {
      deny_tokens: tokenList('deny_tokens', 'denyTokens'),
      ask_tokens: tokenList('ask_tokens', 'askTokens'),
      allow_tokens: tokenList('allow_tokens', 'allowTokens'),
      unknown_action: stringOf('unknown_action', 'unknownAction'),
      out_of_list_action: stringOf('out_of_list_action', 'outOfListAction'),
      readonly_task_command_action: stringOf(
        'readonly_task_command_action', 'readonlyTaskCommandAction',
      ),
      unparsable_action: stringOf('unparsable_action', 'unparsableAction'),
      risk_tokens_version: stringOf('risk_tokens_version', 'riskTokensVersion', 'RISK_TOKENS_VERSION')
        ?? RISK_TOKENS_VERSION,
    },
    // 策略轮询：0 = 只在握手时拉一次；缺省 5 分钟（发现服务端热更新，AC8）
    commandPolicyRefreshMs: timeout(cfg.commandPolicyRefreshMs, 300_000),
    // 是否允许向服务端拉取策略（默认 true；纯离线/演示环境可关）
    commandPolicyFetch: cfg.commandPolicyFetch !== false,
    // D-05：许可缺省超时（0 = 无限期）
    permitTimeoutMs: timeout(cfg.permitTimeoutMs, 8000),
    // B07：ask 停等的审批等待上限与轮询间隔
    approvalWaitMs: num(cfg.approvalWaitMs, 120_000),
    approvalPollMs: num(cfg.approvalPollMs, 1_500),
    hostApproval: cfg.hostApproval !== false,
    confirmedBy: String(cfg.confirmedBy ?? 'op'),
    _detectedOs: detectClientOs(),
  };
}

/** 把 DSH 的 logger 适配成 HubClient / observability 要的 `(level, msg) => void`。 */
function makeLogger(ctx) {
  const logger = ctx?.logger;
  return (level, msg) => {
    const line = String(msg);
    if (logger && typeof logger[level] === 'function') logger[level](line);
    else if (level === 'error') console.error(line);
    else if (level === 'warn') console.warn(line);
    else console.log(line);
  };
}

/**
 * 宿主提示通道（B15 验收：DSH 侧提醒须"可感知"）。
 *
 * 实测约束（2026-12-09）：本版 DSH 组合里**没有**独立的 notification/toast 宿主服务，
 * 因此这里做"机会式"适配：若宿主装配了 `notifications` 服务（`notify/push/send/info`
 * 任一方法），就调它；否则退到插件日志（DSH 的插件日志/输出面板可见）。
 * **不宣称**已接入原生通知气泡——真实可见性需在装有对应服务的宿主上复验。
 *
 * @param {object} ctx
 * @param {(level: string, msg: string) => void} log
 * @returns {(msg: string) => void}
 */
function makeNotifier(ctx, log) {
  let service;
  try {
    service = typeof ctx?.get === 'function' ? ctx.get('notifications') : undefined;
  } catch {
    service = undefined;
  }
  const method = service
    ? ['notify', 'push', 'send', 'info'].find((m) => typeof service[m] === 'function')
    : undefined;
  return (msg) => {
    if (service && method) {
      try {
        Promise.resolve(service[method]({ level: 'warn', source: 'agentguard', message: String(msg) }))
          .catch(() => log('warn', '宿主通知未送达'));
      } catch {
        /* 宿主通知失败不能影响工具调用 */
      }
    }
    log('warn', msg);
  };
}

/**
 * Cordis 插件入口。由 Loader 在激活该行时调用一次。
 *
 * @param {object} ctx   插件作用域上下文
 * @param {Record<string, unknown>} [config] `cordis.patch.yml` 里该行的 config
 */
export function apply(ctx, config) {
  const cfg = normalizeConfig(config);
  const log = makeLogger(ctx);
  const startedAt = Math.floor(Date.now() / 1000);

  // 会话前缀沿用 §4 的 `dsh-<pid>-<startTs>`；每个 agent 再追加自己的 id
  const baseSessionId = `dsh-${process.pid}-${startedAt}`;
  // T16：数据源声明值只算一次，hello 与 session_start 用同一个值，保证两端判定一致
  const reportBody = cfg.reportMessages ? REPORT_BODY.ON : REPORT_BODY.OFF;
  /** T22：下行指令处理器（install 里装配 rollback 后接管；未装配时不认领） */
  let instructionHandler = null;

  const hub = new HubClient({
    hubUrl: cfg.hubUrl,
    token: cfg.token,
    agentName: cfg.agentName,
    pluginVersion: PLUGIN_VERSION,
    heartbeatMs: cfg.heartbeatMs,
    reconnectMinMs: cfg.reconnectMinMs,
    reconnectMaxMs: cfg.reconnectMaxMs,
    maxBuffer: cfg.maxBuffer,
    // D-01：路径上下文身份（真实平台/工作区，缺失时服务端 fail-closed）
    clientOs: cfg.clientOs,
    workspaceRoot: cfg.workspaceRoot,
    host: cfg.host,
    // D-05：许可缺省超时（0 = 无限期）
    permitTimeoutMs: cfg.permitTimeoutMs,
    // T16：数据源策略声明（随 hello 上报）
    reportBody,
    reportBodySource: cfg.reportBodySource,
    logger: log,
    // 下行指令：
    //   - T22 回滚写回由 hooks/rollback.js 认领（只响应 rollback* 指令）；
    //   - C 档 pause/resume 仍未实现 → 返回 undefined/false，HubClient 如实 ack ok:false
    //     + error_code（绝不假装执行成功）。
    onInstruction: (instr) => (instructionHandler ? instructionHandler(instr) : undefined),
  });

  /**
   * 所有资源注册都放在一个 ctx.effect 里：
   * 插件卸载 / 行被覆盖 / HMR 时，Cordis 会调用返回的清理函数。
   */
  const install = () => {
    hub.start();
    const rest = new RestClient({
      // D-13：REST 基地址统一 127.0.0.1（禁止 localhost，避免 Windows IPv6）
      baseUrl: normalizeRestBase(process.env.AGENTGUARD_HTTP || restBaseUrlFromWs(cfg.hubUrl)),
      token: cfg.token,
    });
    // B17f：命令三态词表的**单一来源**（服务端 CommandPolicy 优先 → 本地 config → 内置默认）。
    // 拦截层与观测层都通过下面这个 getter 取同一份快照，避免两处词表漂移。
    const commandPolicy = new CommandPolicyStore({
      local: cfg.commandPolicyLocal,
      rest,
      logger: log,
      refreshMs: cfg.commandPolicyRefreshMs,
      fetchEnabled: cfg.commandPolicyFetch,
      localGuardCommands: cfg.guardCommands,
      localGuardList: cfg.commandGuardList,
    });
    const commandPolicyOf = () => commandPolicy.current();
    // 决定 2-C：生效的"管不管/管哪些"由 store 单调合并（服务端只能更严），
    // 因此拦截层与观测层都传**函数**而不是快照值。
    const guardCommandsOf = () => commandPolicy.effectiveGuardCommands();
    const commandGuardListOf = () => commandPolicy.effectiveCommandGuardList();

    const registeredSessions = new Set();
    const configuredTask = cfg.workspaceRegistration ? '' : cfg.taskId;
    const observability = installObservability(ctx, hub, {
      baseSessionId,
      runtimeId,
      reportEvents: cfg.reportEvents,
      reportMessages: cfg.reportMessages,
      permitsMessageBody: () => hub.connected && hub.messageBodyAllowed,
      canReportSession: (sessionId) => !cfg.workspaceRegistration || registeredSessions.has(sessionId),
      // T16：声明值与实际行为同源（`reportMessages` 决定 on/off）
      reportBody,
      dataSourceSource: cfg.reportBodySource,
      // T22：写前快照采集（只读；失败不阻断写入）
      reportSnapshots: cfg.reportSnapshots,
      snapshotAfterPermit: true,
      snapshotMaxBytes: cfg.snapshotMaxBytes,
      workspaceRoot: cfg.workspaceRoot,
      // B15/B17f：命令纳管状态、名单与三态词表必须进审计，且与拦截层同一口径
      guardCommands: guardCommandsOf,
      commandGuardList: commandGuardListOf,
      commandPolicy: commandPolicyOf,
      logger: log,
    });
    // T22：回滚写回（Hub → 插件）。**只在收到服务端 rollback* 指令时**动文件：
    // 本模块不订阅宿主事件、不做定时任务，因此"无用户触发 = 零改动"。
    const rollback = installRollback(ctx, hub, {
      enabled: cfg.rollbackRestore,
      requireTrigger: cfg.rollbackRequireTrigger,
      workspaceRoot: cfg.workspaceRoot,
      maxBytes: cfg.snapshotMaxBytes,
      logger: log,
      reportEvent: observability.report,
      reportToSession: observability.reportToSession,
    });
    instructionHandler = rollback.handle;
    // 会话 -> 绑定 Promise 缓存（resolve 为 taskId；**失败不缓存**，等下次重试）
    const sessionBind = new Map();
    /** 见过的 agent（sessionId → agent）：Hub 重连后据此补绑定（§5.6） */
    const knownAgents = new Map();
    const sessionIdOf = observability.sessionIdOf;

    /** 会话绑定（幂等；成功结果缓存，失败/异常**删除缓存**以便重试）。 */
    const startBinding = (agent) => {
      const sessionId = sessionIdOf(agent);
      if (!sessionId || (!configuredTask && !cfg.workspaceRegistration)) return Promise.resolve('');
      knownAgents.set(sessionId, agent);
      if (sessionBind.has(sessionId)) return sessionBind.get(sessionId);
      const title = agent?.session?.title;
      const fields = {
          clientOs: cfg.clientOs,
          workspaceRoot: cfg.workspaceRoot,
          host: cfg.host,
          runtimeId,
          ...(typeof title === 'string' && title.trim() ? { conversationTitle: title.trim().slice(0, 160) } : {}),
      };
      const pending = (configuredTask
        ? rest.bindSession(sessionId, configuredTask, fields)
        : rest.registerWorkspace(sessionId, fields))
        .then((res) => {
          if (sessionBind.get(sessionId) !== pending) return '';
          if (res.ok) {
            const taskId = configuredTask || res.taskId;
            const firstRegistration = !registeredSessions.has(sessionId);
            registeredSessions.add(sessionId);
            if (cfg.workspaceRegistration && firstRegistration) observability.announceSession(agent, 'workspace');
            log('info', `[agentguard] 会话绑定成功 ${sessionId} -> ${taskId}`);
            return taskId;
          }
          // 失败不缓存：Hub 后启动/网络抖动恢复后可以重试
          if (sessionBind.get(sessionId) === pending) sessionBind.delete(sessionId);
          log('warn', configuredTask ? `[agentguard] 会话绑定失败 ${sessionId}` :
            '[agentguard] 工作区等待确认。请检查控制台「待处理」，确认后重试操作。');
          return '';
        })
        .catch((err) => {
          if (sessionBind.get(sessionId) === pending) sessionBind.delete(sessionId);
          log('error', `[agentguard] 会话绑定异常 ${sessionId}：${err}`);
          return '';
        });
      sessionBind.set(sessionId, pending);
      return pending;
    };

    /** 枚举当前存活 agent（`agents` 是可选服务，缺失时返回空数组）。 */
    const liveAgents = () => {
      try {
        const agents = (typeof ctx.get === 'function' ? ctx.get('agents') : undefined) ?? ctx.agents;
        return typeof agents?.list === 'function' ? agents.list() : [];
      } catch (err) {
        log('warn', `[agentguard] 枚举既有 agent 失败（跳过）：${String(err)}`);
        return [];
      }
    };

    /** Hub 连上（含重连）后补绑定：覆盖"插件先启动、Hub 后启动"的场景。 */
    const rebindAll = () => {
      for (const a of liveAgents()) void startBinding(a);
      for (const agent of knownAgents.values()) void startBinding(agent);
    };

    // 等待会话绑定完成；未配置任务返回 ''（按未绑定处理，权威判定在 Hub）
    const ensureBound = async (sessionId) => {
      const pending = sessionBind.get(sessionId);
      if (pending === undefined) {
        const agent = knownAgents.get(sessionId) ?? liveAgents().find(item => sessionIdOf(item) === sessionId);
        return agent ? await startBinding(agent) : '';
      }
      return await pending;
    };

    // 新会话建立时绑定
    const disposeBind = ctx.on('agent/created', ({ agent }) => {
      void startBinding(agent);
    });
    const disposeTracking = ctx.on('agent/disposed', ({ agent }) => {
      const sid = sessionIdOf(agent);
      if (knownAgents.get(sid) === agent) {
        knownAgents.delete(sid);
        sessionBind.delete(sid);
        registeredSessions.delete(sid);
      }
    });

    // Hub 每次握手成功（首次 / 重连）都补一次绑定，避免"Hub 后启动 → 永远未绑定"
    const offReady = hub.on('ready', rebindAll);
    // B17f：握手成功（含重连）时刷新一次命令分级策略（服务端策略可能已热更新）
    const offReadyPolicy = hub.on('ready', () => {
      void commandPolicy.refresh();
    });
    // 启动即拉一次 + 按间隔轮询（服务端未实现时 404 → 本地兜底，只记一条日志）
    commandPolicy.start();

    // 插件可能在**会话中途**启用，`agent/created` 不会重放；这里给既有 agent 补绑定
    const live = liveAgents();
    for (const a of live) void startBinding(a);
    if (live.length > 0) log('info', `[agentguard] 已为 ${live.length} 个既有会话补发起绑定`);

    const checkCollaboration = process.env.AGENTGUARD_DSH_COLLAB === '1'
      ? collaborationNotifier(rest, runtimeId, makeNotifier(ctx, log),
          (agent, sid) => knownAgents.get(sid) === agent && registeredSessions.has(sid)) : undefined;
    const intercept = installIntercept(ctx, hub, rest, {
      checkCollaboration,
      logger: log,
      sessionIdOf,
      ensureBoundOf: ensureBound,
      runtimeId: configuredTask || cfg.workspaceRegistration ? runtimeId : undefined,
      requireWorkspaceApproval: cfg.workspaceRegistration,
      // B15：命令类**默认纳管**（工具名级）；B07：ask 走停等
      guardCommands: guardCommandsOf,
      commandGuardList: commandGuardListOf,
      // B17f：三态词表（服务端优先/本地兜底）——与观测层同一份快照
      commandPolicy: commandPolicyOf,
      // AC11：Hub 不可达时命令类按本地策略兜底
      offlineFallback: !cfg.workspaceRegistration && cfg.offlineFallback,
      requireBinding: cfg.requireBinding,
      timeoutMs: cfg.permitTimeoutMs,
      // B07：审批停等（宿主 approval seam > answerer > Hub 轮询，超时收口）
      approvalWaitMs: cfg.approvalWaitMs,
      approvalPollMs: cfg.approvalPollMs,
      hostApproval: cfg.hostApproval,
      confirmedBy: cfg.confirmedBy,
      // B15：宿主提示（宿主通知服务不可用则退到插件日志）
      notify: makeNotifier(ctx, log),
      // 复用 A 档通道上报 approval_asked / approval_decided
      reportEvent: observability.report,
      recordWriteSnapshot: observability.recordWriteSnapshot,
    });

    log(
      'info',
      `[agentguard] 插件已启动：hub=${cfg.hubUrl} session=${baseSessionId} `
      + `client_os=${cfg.clientOs} workspace=${cfg.workspaceRoot} `
      + `guardCommands=${guardCommandsOf() ? 'on' : 'off'} `
      + `commandGuardList=[${(commandGuardListOf() ?? cfg.commandGuardList).join(',')}] `
      + `commandPolicy=${commandPolicy.current().source}/${commandPolicy.current().version} `
      + `approvalWait=${Math.round(cfg.approvalWaitMs / 1000)}s hostApproval=${cfg.hostApproval}`,
    );
    // T16/T22 声明与能力：启动即可见"本端数据源策略 / 快照 / 回滚写回"是否开启，
    // 便于真机与联调直接核对，避免"声明一套、跑另一套"。
    log(
      'info',
      `[agentguard] 安全加固声明：report_body=${reportBody}（来源 ${cfg.reportBodySource}）`
      + ` snapshot=${cfg.reportSnapshots ? `on（≤${cfg.snapshotMaxBytes}B）` : 'off'}`
      + ` rollbackRestore=${cfg.rollbackRestore ? 'on' : 'off'}`
      + `（requireTrigger=${cfg.rollbackRequireTrigger ? 'on' : 'off'}）`,
    );
    const stopWatching = watchCollaboration(checkCollaboration, () => knownAgents.values(), sessionIdOf);
    return () => {
      stopWatching();
      log('info', '[agentguard] 插件卸载中');
      instructionHandler = null;
      intercept.dispose();
      rollback.dispose();
      commandPolicy.stop();
      if (typeof disposeBind === 'function') disposeBind();
      if (typeof disposeTracking === 'function') disposeTracking();
      if (typeof offReady === 'function') offReady();
      if (typeof offReadyPolicy === 'function') offReadyPolicy();
      observability.dispose();
      hub.stop();
    };
  };

  if (typeof ctx?.effect === 'function') {
    ctx.effect(install);
  } else {
    // 极端兜底：极简测试桩没有 effect 时直接装配（不影响真实宿主）
    install();
  }

  // 便于测试/排障：不参与契约，只是把实例挂到上下文上。
  // `runtimeId` 一并暴露：绑定/许可帧都带它，服务端据此判定"Agent 进程是否已更换"；
  // 测试里若绕过本文件直接装配 intercept，必须传同一个值，否则许可会被服务端按
  // `E_SESSION_RUNTIME` 拒掉（这不是被测行为）。
  return { hub, baseSessionId, runtimeId };
}

export default apply;
