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

import { HubClient } from './hub_client.js';
import { installObservability } from './hooks/observability.js';
import { installIntercept } from './hooks/intercept.js';
import { RestClient, restBaseUrlFromWs } from './rest_client.js';

/** 插件在 hello 里声明的版本，同时用于日志排查。 */
const PLUGIN_VERSION = '0.1.0';

/**
 * 可选服务：`tools` 服务提供 `tools/pre-execute` / `tools/result` 事件。
 * 声明 inject 让插件在没有该服务的组合里保持未激活，而不是激活后抛错。
 */
export const inject = ['tools'];

/**
 * 归一化 + 校验配置（手写而非 schemastery，理由见文件头）。
 * @param {Record<string, unknown> | undefined} raw
 * @returns {{hubUrl: string, token: string, agentName: string, heartbeatMs: number,
 *            reconnectMinMs: number, reconnectMaxMs: number, maxBuffer: number,
 *            reportEvents: boolean, taskId: string}}
 */
export function normalizeConfig(raw) {
  const cfg = raw ?? {};
  const hubUrl = String(cfg.hubUrl ?? 'ws://127.0.0.1:8080/ws/agent');
  if (!/^wss?:\/\//.test(hubUrl)) {
    throw new TypeError(`AgentGuard: hubUrl 必须是 ws:// 或 wss:// 开头，收到 ${hubUrl}`);
  }
  const num = (v, fallback) => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : fallback;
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
    taskId: String(cfg.taskId ?? ''),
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
    logger: log,
    // C 档占位：阶段 3 在这里接 pause/resume 的无损暂停实现。
    // 现在返回 false，HubClient 会如实 ack ok:false（不假装执行成功）。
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
      logger: log,
    });
    const rest = new RestClient({
      baseUrl: process.env.AGENTGUARD_HTTP || restBaseUrlFromWs(cfg.hubUrl),
      token: cfg.token,
    });
    // 会话 -> 绑定 Promise 缓存（resolve 为 taskId，失败/未绑定 resolve 为 ''）
    const sessionBind = new Map();
    const sessionIdOf = observability.sessionIdOf;

    // 等待会话绑定完成；未配置任务或尚未发起绑定时返回 ''（按未绑定处理）
    const ensureBound = async (sessionId) => {
      if (!cfg.taskId) return '';
      const pending = sessionBind.get(sessionId);
      if (pending === undefined) return '';
      return await pending;
    };

    // 会话建立时发起任务绑定（Promise 缓存；同一 session 只缓存一个 Promise，幂等）
    const disposeBind = cfg.taskId
      ? ctx.on('agent/created', ({ agent }) => {
          const sessionId = sessionIdOf(agent);
          if (sessionBind.has(sessionId)) return;
          sessionBind.set(sessionId, rest.bindSession(sessionId, cfg.taskId)
            .then((res) => {
              if (res.ok) {
                log('info', `[agentguard] 会话绑定成功 ${sessionId} -> ${cfg.taskId}`);
                return cfg.taskId;
              }
              log('warn', `[agentguard] 会话绑定失败 ${sessionId}（保持未绑定）`);
              return '';
            })
            .catch((err) => {
              log('error', `[agentguard] 会话绑定异常 ${sessionId}：${err}`);
              return '';
            }));
        })
      : () => {};

    const intercept = installIntercept(ctx, hub, rest, {
      logger: log,
      sessionIdOf,
      ensureBoundOf: ensureBound,
    });

    log('info', `[agentguard] 插件已启动：hub=${cfg.hubUrl} session=${baseSessionId}`);
    return () => {
      log('info', '[agentguard] 插件卸载中');
      intercept.dispose();
      if (typeof disposeBind === 'function') disposeBind();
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
