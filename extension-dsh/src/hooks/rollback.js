/**
 * T22 回滚写回（Hub → 插件）的接收端。
 *
 * 部署形态：Hub 在华为云 ECS、宿主在本机（跨网络）。服务端**不能**直接读写宿主文件，
 * 因此回滚链路是：插件写前上传快照 → 服务端存储 → 用户在网页点回滚 → 服务端**下发
 * 恢复内容** → 插件写回 → 插件回报结果。
 *
 * 本文件只做"接收 + 校验 + 写回 + 回报"，三条红线：
 *   1. **只由服务端指令触发**：本模块不订阅任何宿主事件、不做定时任务，唯一的入口是
 *      `handle(instruction)`；没有指令就没有任何文件改动（零自动改动）。
 *   2. **必须有用户触发证据**：契约 `POST /rollback` 要求 `triggered_by`；下发里缺这个
 *      主体信息时**拒绝执行**（`E_ROLLBACK_NO_TRIGGER`），避免"系统自己回滚"。
 *   3. **如实回报**：写回成功/失败/冲突逐项回报，附写回后的 `content_digest`，供服务端
 *      校验"哈希=操作前"；绝不谎报成功。
 *
 * 下发的帧形态（沿用 Hub 既有 `instruction` 帧，不新增帧类型）：
 * ```json
 * {"type":"instruction","instruction_id":"…","action":"rollback_restore","scope":"operation",
 *  "args":{"operation_id":"…","path":"…","content":"…","content_digest":"sha256:…",
 *          "expect_current_digest":"sha256:…", "remove":false, "mode":"file_chain",
 *          "triggered_by":"admin", "session_id":"…"}}
 * ```
 * `action` 以 `rollback` 开头即视为回滚类（`rollback_restore` / `rollback` 都认）。
 */

import { EVENT_TYPE } from '../protocol.js';
import { verifyRollbackPath } from '../resource_identity.js';
import {
  E_ROLLBACK_WRITE_FAILED,
  restoreFileContent,
} from './write_snapshot.js';

/** 缺用户触发主体时的错误码（design 2.2.1 统一错误码表内已有同名码）。 */
export const E_ROLLBACK_NO_TRIGGER = 'E_ROLLBACK_NO_TRIGGER';
/** 本插件不支持该回滚下发（配置关闭等）。 */
export const E_CAPABILITY_UNSUPPORTED = 'E_CAPABILITY_UNSUPPORTED';

/** 该 `action` 是否属于回滚类下发（其它指令一律不认领，交回 HubClient 的默认回执）。 */
export function isRollbackAction(action) {
  return /^rollback/i.test(String(action ?? '').trim());
}

/**
 * 安装回滚写回处理器。
 *
 * @param {object} ctx Cordis 上下文（当前未使用，保留给宿主能力；不订阅事件）
 * @param {object} hub HubClient（当前未使用；回报走 reportEvent 的事件通道）
 * @param {object} opts
 * @param {boolean} [opts.enabled] 是否允许写回（默认 true；false → 一律回 `E_CAPABILITY_UNSUPPORTED`）
 * @param {boolean} [opts.requireTrigger] 是否要求下发带用户触发主体（**默认 true**）
 * @param {string} [opts.workspaceRoot] 相对路径解析根
 * @param {number} [opts.maxBytes] 写回内容上限（防超限误写）
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @param {(type: string, payload: object, agent?: any) => void} [opts.reportEvent]
 *        通用事件上报（走 A 档通道，落到本插件基础会话）
 * @param {(sessionId: string, type: string, payload: object) => void} [opts.reportToSession]
 *        指定会话上报（下发里带 `session_id` 时用，保证审计落在原会话）
 * @returns {{handle: (instr: any) => Promise<object|undefined>, dispose: () => void, stats: () => object}}
 */
export function installRollback(ctx, hub, opts = {}) {
  const log = opts.logger ?? (() => {});
  const enabled = opts.enabled !== false;
  const requireTrigger = opts.requireTrigger !== false;
  const reportEvent = typeof opts.reportEvent === 'function' ? opts.reportEvent : () => {};
  const reportToSession = typeof opts.reportToSession === 'function' ? opts.reportToSession : null;
  /** @type {Array<object>} 最近写回结果（排障/自测用，不参与契约） */
  const history = [];

  const emit = (sessionId, payload) => {
    try {
      if (sessionId && reportToSession) reportToSession(sessionId, EVENT_TYPE.FILE_EDITED, payload);
      else reportEvent(EVENT_TYPE.FILE_EDITED, payload);
    } catch (err) {
      log('warn', `[rollback] 回滚结果上报失败（不影响写回结论）：${String(err)}`);
    }
  };

  /**
   * 处理一条下行指令。
   *
   * @param {any} instr
   * @returns {Promise<object|undefined>} 非回滚类返回 `undefined`（不认领）；回滚类返回
   *   `{ok, result, reason, error_code?, operation_id, path?, content_digest?}`，
   *   由 HubClient 组装 `instruction_ack`。
   */
  const handle = async (instr) => {
    const action = String(instr?.action ?? '');
    if (!isRollbackAction(action)) return undefined;

    const args = (instr?.args && typeof instr.args === 'object')
      ? instr.args
      : (instr?.payload && typeof instr.payload === 'object' ? instr.payload : {});
    const operationId = String(args.operation_id ?? args.operationId ?? '').trim();
    const sessionId = String(args.session_id ?? args.sessionId ?? '').trim();
    const triggeredBy = String(
      args.triggered_by ?? args.triggeredBy ?? instr?.triggered_by ?? '',
    ).trim();
    const mode = String(args.mode ?? '').trim() || null;
    const instructionId = instr?.instruction_id ?? null;
    const base = {
      action: 'rollback_restore',
      instruction_id: instructionId,
      operation_id: operationId || null,
      triggered_by: triggeredBy || null,
      mode,
    };

    const finish = (outcome) => {
      const result = { ...base, ...outcome };
      history.push(result);
      if (history.length > 50) history.shift();
      emit(sessionId, {
        // 如实记录"这是一次回滚写回"（`file_edited` 既有类型，payload 只增字段）
        rollback: true,
        rollback_mode: mode,
        operation_id: operationId || null,
        instruction_id: instructionId,
        triggered_by: triggeredBy || null,
        result: result.result,
        ...(result.path ? { path: result.path } : {}),
        ...(result.content_digest ? { content_digest: result.content_digest } : {}),
        ...(result.noop ? { noop: true } : {}),
        ...(result.removed ? { removed: true } : {}),
        ...(result.error_code ? { error_code: result.error_code } : {}),
        ...(result.reason ? { reason: result.reason } : {}),
      });
      log(
        result.ok ? 'info' : 'warn',
        `[rollback] 写回${result.ok ? '成功' : '未完成'} operation=${operationId || '-'} `
        + `path=${result.path ?? '-'} result=${result.result}${result.error_code ? ` code=${result.error_code}` : ''}`,
      );
      return result;
    };

    // 1) 能力开关
    if (!enabled) {
      return finish({
        ok: false,
        result: 'failed',
        error_code: E_CAPABILITY_UNSUPPORTED,
        reason: '插件配置关闭了回滚写回（rollbackRestore=false），未改动任何文件',
      });
    }
    // 2) 用户触发证据（红线：不得自动改文件）
    if (requireTrigger && !triggeredBy) {
      return finish({
        ok: false,
        result: 'failed',
        error_code: E_ROLLBACK_NO_TRIGGER,
        reason: '回滚下发缺少用户触发主体（triggered_by），拒绝改动文件',
      });
    }
    // 3) 操作标识（T21 账本定位）
    if (!operationId) {
      return finish({
        ok: false,
        result: 'failed',
        error_code: 'E_OPERATION_NOT_FOUND',
        reason: '回滚下发缺少 operation_id，无法定位操作账本',
      });
    }

    // 4) 写回（内容/摘要/冲突全部在 restoreFileContent 里逐项校验）
    let outcome;
    try {
      verifyRollbackPath(args.path, opts.workspaceRoot);
      await hub.validateRollbackLease(args.lease_id, args.path, sessionId);
      verifyRollbackPath(args.path, opts.workspaceRoot);
      outcome = restoreFileContent({
        path: args.path,
        content: args.content,
        contentDigest: args.content_digest ?? args.contentDigest,
        expectCurrentDigest: args.expect_current_digest ?? args.expectCurrentDigest,
        remove: args.remove === true,
        workspaceRoot: opts.workspaceRoot,
        maxBytes: opts.maxBytes,
      });
    } catch (err) {
      // 兜底：任何意外都以"失败"回报，绝不假装成功
      outcome = {
        ok: false,
        result: 'failed',
        error_code: E_ROLLBACK_WRITE_FAILED,
        reason: `写回异常：${String(err)}`,
        path: null,
      };
    }
    return finish(outcome);
  };

  log(
    'info',
    `[rollback] 回滚写回已装配（enabled=${enabled}，requireTrigger=${requireTrigger}，`
    + '仅响应服务端 rollback* 指令，无指令零改动）',
  );

  return {
    handle,
    dispose: () => {
      history.length = 0;
    },
    /** 最近写回结果快照（排障/自测用）。 */
    stats: () => history.slice(),
  };
}
