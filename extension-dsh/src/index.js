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

import { HubClient } from './hub_client.js';
import { installObservability } from './hooks/observability.js';
import { installIntercept } from './hooks/intercept.js';
import { RestClient, normalizeRestBase, restBaseUrlFromWs } from './rest_client.js';
import { DEFAULT_COMMAND_TOOLS, detectClientOs, normalizeClientOs } from './protocol.js';

/** 插件在 hello 里声明的版本，同时用于日志排查。 */
const PLUGIN_VERSION = '0.1.0';

/**
 * 可选服务：`tools` 服务提供 `tools/pre-execute` / `tools/result` 事件。
 * 声明 inject 让插件在没有该服务的组合里保持未激活，而不是激活后抛错。
 */
export const inject = ['tools'];

/**
 * 归一化 + 校验配置（手写而非 schemastery，理由见文件头）。
 *
 * 新增（R-1 / D-01、D-06）：
 *   - `clientOs`：`windows`|`posix`；缺省按**真实平台**推断，绝不写死 posix
 *   - `workspaceRoot`：本次工作区根；缺省按宿主 cwd
 *   - `host`：宿主标识；缺省 `os.hostname()`
 *   - `guardCommands`：是否把命令类工具纳入 B 档（默认 false，D-6 未裁决）
 *   - `requireBinding`：是否要求本地绑定成功才放行（默认 false，权威判定在 Hub）
 *   - `permitTimeoutMs`：许可缺省超时；0 = 无限期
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
    // D-06 / 绑定策略
    guardCommands: cfg.guardCommands === true,
    // D-6 裁决 A2：命令工具按**工具名**判定，名单可配置（默认见 protocol.js）
    commandGuardList: Array.isArray(cfg.commandGuardList) && cfg.commandGuardList.length > 0
      ? cfg.commandGuardList.map((x) => String(x))
      : DEFAULT_COMMAND_TOOLS,
    requireBinding: cfg.requireBinding === true,
    // D-05：许可缺省超时（0 = 无限期）
    permitTimeoutMs: timeout(cfg.permitTimeoutMs, 8000),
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
    const observability = installObservability(ctx, hub, {
      baseSessionId,
      reportEvents: cfg.reportEvents,
      reportMessages: cfg.reportMessages,
      logger: log,
    });
    const rest = new RestClient({
      // D-13：REST 基地址统一 127.0.0.1（禁止 localhost，避免 Windows IPv6）
      baseUrl: normalizeRestBase(process.env.AGENTGUARD_HTTP || restBaseUrlFromWs(cfg.hubUrl)),
      token: cfg.token,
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
      const pending = rest
        .bindSession(sessionId, cfg.taskId, {
          clientOs: cfg.clientOs,
          workspaceRoot: cfg.workspaceRoot,
          host: cfg.host,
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
      // D-06：命令类默认不纳入 B 档；D-02 的绑定校验默认关闭（权威在 Hub）
      guardCommands: cfg.guardCommands,
      commandGuardList: cfg.commandGuardList,
      requireBinding: cfg.requireBinding,
      timeoutMs: cfg.permitTimeoutMs,
      // 复用 A 档通道上报 approval_asked / approval_decided
      reportEvent: observability.report,
    });

    log(
      'info',
      `[agentguard] 插件已启动：hub=${cfg.hubUrl} session=${baseSessionId} `
      + `client_os=${cfg.clientOs} workspace=${cfg.workspaceRoot} guardCommands=${cfg.guardCommands}`,
    );
    return () => {
      log('info', '[agentguard] 插件卸载中');
      intercept.dispose();
      if (typeof disposeBind === 'function') disposeBind();
      if (typeof offReady === 'function') offReady();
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
