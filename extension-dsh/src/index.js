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
import { randomUUID } from 'node:crypto';

const runtimeId = randomUUID();

import { HubClient } from './hub_client.js';
import { installObservability } from './hooks/observability.js';
import { installIntercept } from './hooks/intercept.js';
import { RestClient, normalizeRestBase, restBaseUrlFromWs } from './rest_client.js';
import { DEFAULT_COMMAND_TOOLS, detectClientOs, normalizeClientOs } from './protocol.js';
import { CommandPolicyStore } from './command_policy.js';
import { RISK_TOKENS_VERSION } from './command_risk.js';

/** 插件在 hello 里声明的版本，同时用于日志排查。
 *  0.3.0：B17f（命令三态词表对齐 + permit 帧三态字段 + 引号/参数位误报修复）。
 *  0.3.1：AC11 离线兜底 + AC2/AC10 命令级审批重放 + TC-C2/C5 审批事实注入（agent.inject）。 */
const PLUGIN_VERSION = '0.3.1';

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
 * @param {Record<string, unknown> | undefined} raw
 */
export function normalizeConfig(raw) {
  const cfg = raw ?? {};
  const hubUrl = String(process.env.AGENTGUARD_DSH_WS?.trim()
    || (cfg.hubUrl ?? 'ws://127.0.0.1:8080/ws/agent'));
  if (!/^wss?:\/\//.test(hubUrl)) {
    throw new TypeError(`AgentGuard: hubUrl 必须是 ws:// 或 wss:// 开头，收到 ${hubUrl}`);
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
    token: String(cfg.token ?? process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me'),
    agentName: String(cfg.agentName ?? 'dsh'),
    heartbeatMs: num(cfg.heartbeatMs, 10_000),
    reconnectMinMs: num(cfg.reconnectMinMs, 1_000),
    reconnectMaxMs: num(cfg.reconnectMaxMs, 30_000),
    maxBuffer: num(cfg.maxBuffer, 500),
    reportEvents: cfg.reportEvents !== false,
    // OQ-10：是否上报 message_added（**会上报消息正文**，默认关闭，需显式开启）
    reportMessages: cfg.reportMessages === true,
    taskId: String(process.env.AGENTGUARD_DSH_TASK?.trim() || (cfg.taskId ?? '')),
    // D-01：路径上下文身份（真实宿主/配置，不许写死）
    clientOs: normalizeClientOs(cfg.clientOs),
    workspaceRoot: String(cfg.workspaceRoot ?? process.env.AGENTGUARD_WORKSPACE ?? process.cwd()),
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
        service[method]({ level: 'warn', source: 'agentguard', message: String(msg) });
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
    logger: log,
    // C 档占位：阶段 3 在这里接 pause/resume 的无损暂停实现。
    // 现在返回 false，HubClient 会如实 ack ok:false + error_code（不假装执行成功）。
    onInstruction: () => false,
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

    const observability = installObservability(ctx, hub, {
      baseSessionId,
      runtimeId,
      reportEvents: cfg.reportEvents,
      reportMessages: cfg.reportMessages,
      // B15/B17f：命令纳管状态、名单与三态词表必须进审计，且与拦截层同一口径
      guardCommands: guardCommandsOf,
      commandGuardList: commandGuardListOf,
      commandPolicy: commandPolicyOf,
      logger: log,
    });
    // 会话 -> 绑定 Promise 缓存（resolve 为 taskId；**失败不缓存**，等下次重试）
    const sessionBind = new Map();
    /** 见过的 agent（sessionId → agent）：Hub 重连后据此补绑定（§5.6） */
    const knownAgents = new Map();
    const sessionIdOf = observability.sessionIdOf;

    /** 会话绑定（幂等；成功结果缓存，失败/异常**删除缓存**以便重试）。 */
    const startBinding = (agent) => {
      const sessionId = sessionIdOf(agent);
      if (!sessionId || !cfg.taskId) return Promise.resolve('');
      knownAgents.set(sessionId, agent);
      if (sessionBind.has(sessionId)) return sessionBind.get(sessionId);
      const title = agent?.session?.title;
      const pending = rest
        .bindSession(sessionId, cfg.taskId, {
          clientOs: cfg.clientOs,
          workspaceRoot: cfg.workspaceRoot,
          host: cfg.host,
          runtimeId,
          ...(typeof title === 'string' && title.trim() ? { conversationTitle: title.trim().slice(0, 160) } : {}),
        })
        .then((res) => {
          if (res.ok) {
            log('info', `[agentguard] 会话绑定成功 ${sessionId} -> ${cfg.taskId}`);
            return cfg.taskId;
          }
          // 失败不缓存：Hub 后启动/网络抖动恢复后可以重试
          sessionBind.delete(sessionId);
          log('warn', `[agentguard] 会话绑定失败 ${sessionId}（保持未绑定，连接恢复后重试）`);
          return '';
        })
        .catch((err) => {
          sessionBind.delete(sessionId);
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
      if (!cfg.taskId) return;
      for (const a of liveAgents()) void startBinding(a);
      for (const agent of knownAgents.values()) void startBinding(agent);
    };

    // 等待会话绑定完成；未配置任务返回 ''（按未绑定处理，权威判定在 Hub）
    const ensureBound = async (sessionId) => {
      if (!cfg.taskId) return '';
      const pending = sessionBind.get(sessionId);
      if (pending === undefined) return '';
      return await pending;
    };

    // 新会话建立时绑定
    const disposeBind = cfg.taskId
      ? ctx.on('agent/created', ({ agent }) => {
          void startBinding(agent);
        })
      : () => {};

    // Hub 每次握手成功（首次 / 重连）都补一次绑定，避免"Hub 后启动 → 永远未绑定"
    const offReady = hub.on('ready', rebindAll);
    // B17f：握手成功（含重连）时刷新一次命令分级策略（服务端策略可能已热更新）
    const offReadyPolicy = hub.on('ready', () => {
      void commandPolicy.refresh();
    });
    // 启动即拉一次 + 按间隔轮询（服务端未实现时 404 → 本地兜底，只记一条日志）
    commandPolicy.start();

    // 插件可能在**会话中途**启用，`agent/created` 不会重放；这里给既有 agent 补绑定
    if (cfg.taskId) {
      const live = liveAgents();
      for (const a of live) void startBinding(a);
      if (live.length > 0) log('info', `[agentguard] 已为 ${live.length} 个既有会话补发起绑定`);
    } else {
      log('warn', '[agentguard] 未配置 taskId：不做会话绑定，文件裁决交由 Hub（会 deny 未绑定会话）');
    }

    const intercept = installIntercept(ctx, hub, rest, {
      logger: log,
      sessionIdOf,
      ensureBoundOf: ensureBound,
      runtimeId: cfg.taskId ? runtimeId : undefined,
      // B15：命令类**默认纳管**（工具名级）；B07：ask 走停等
      guardCommands: guardCommandsOf,
      commandGuardList: commandGuardListOf,
      // B17f：三态词表（服务端优先/本地兜底）——与观测层同一份快照
      commandPolicy: commandPolicyOf,
      // AC11：Hub 不可达时命令类按本地策略兜底
      offlineFallback: cfg.offlineFallback,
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
    return () => {
      log('info', '[agentguard] 插件卸载中');
      intercept.dispose();
      commandPolicy.stop();
      if (typeof disposeBind === 'function') disposeBind();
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

  // 便于测试/排障：不参与契约，只是把实例挂到上下文上
  return { hub, baseSessionId };
}

export default apply;
