/**
 * B 档（拦截）：在 `tools/pre-execute` waterfall 中 await `requestPermit(operation)`，
 * deny 阻断、ask 走追加授权闭环；不污染 A 档观测语义（design D3）。
 *
 * 与 A 档 observability.js 的区别：
 *   - observability.js 的 `tools/pre-execute` 永远 `return next()`（只观测）；
 *   - 本监听器在受支持的文件读写工具上 await permit，deny/超时/拒绝时**不 next()**，
 *     从而真正阻断工具执行（文件不落地）。
 *
 * operation 判定：`READ_TOOL_RE`（protocol.js）/`WRITE_TOOL_RE`（observability.js）。
 * 命令类/观测类工具返回 null → 直接 `next()`，不拦截。
 */

import { readSync } from 'node:fs';
import { READ_TOOL_RE } from '../protocol.js';
import { WRITE_TOOL_RE, extractPath } from './observability.js';

/** 由工具名判定受支持的文件读写操作；非文件读写返回 null。 */
function resolveOperation(toolName) {
  const name = String(toolName ?? '');
  if (READ_TOOL_RE.test(name)) return 'read';
  if (WRITE_TOOL_RE.test(name)) return 'write';
  return null;
}

/** 阻塞等待 stdin 输入的最小实现（fail-closed：无 TTY 时默认拒绝）。 */
function promptLine(prompt) {
  process.stderr.write(prompt);
  if (!process.stdin.isTTY) {
    process.stderr.write('[AgentGuard] stdin 非 TTY，无法交互，默认拒绝（fail-closed）\n');
    return '';
  }
  const buf = Buffer.alloc(1024);
  const n = readSync(0, buf, 0, buf.length);
  return buf.toString('utf8', 0, n).trim();
}

/**
 * 默认追加授权审批交互；精确宿主审批 API 名待实测确认。
 * @returns {Promise<'confirm' | 'reject'>}
 */
async function defaultEscalate(req) {
  const answer = promptLine(
    `[AgentGuard] 追加授权：task=${req.task_id} path=${req.path} op=${req.operation} reason=${req.reason}\n` +
    '确认放行？(y/n): ',
  );
  return answer.toLowerCase().startsWith('y') ? 'confirm' : 'reject';
}

/**
 * 安装 B 档拦截监听器。
 *
 * @param {object} ctx                 Cordis 上下文（插件作用域）
 * @param {import('../hub_client.js').HubClient} hub
 * @param {import('../rest_client.js').RestClient} rest
 * @param {object} opts
 * @param {(level: string, msg: string) => void} [opts.logger]
 * @param {(agent: any) => string} [opts.sessionIdOf]  复用 observability 的会话 id 映射
 * @param {(sessionId: string) => string} [opts.sessionTaskOf] 返回会话绑定的 taskId（空=未绑定）
 * @param {(req: object) => Promise<'confirm'|'reject'>} [opts.escalate] 追加授权审批交互
 * @returns {{dispose: () => void}}
 */
export function installIntercept(ctx, hub, rest, opts = {}) {
  const log = opts.logger ?? (() => {});
  const sessionIdOf = opts.sessionIdOf ?? (() => '');
  const ensureBoundOf = opts.ensureBoundOf ?? (async () => '');
  const escalate = opts.escalate ?? defaultEscalate;
  const timeoutMs = opts.timeoutMs ?? 8000;

  const listener = async (exec, next) => {
    const tool = exec?.name ?? 'unknown';
    const operation = resolveOperation(tool);

    // 非文件读写（命令类/观测类）不拦截，决策权交还后续监听器
    if (!operation) return next();

    const sessionId = sessionIdOf(exec?.agent) || String(exec?.agent?.id ?? '');
    const path = extractPath(exec?.arguments) ?? '';

    // 执行前等待会话绑定完成；未绑定/失败 → fail-closed 阻断
    const taskId = await ensureBoundOf(sessionId);
    if (!taskId) {
      throw new Error('AgentGuard 会话未绑定任务（fail-closed），拒绝文件操作');
    }

    let perm;
    try {
      perm = await hub.requestPermit({
        sessionId,
        tool,
        path,
        operation,
        args: exec?.arguments,
        timeoutMs,
        signal: exec?.signal,
      });
    } catch (err) {
      // HUB_OFFLINE / TIMEOUT / ABORTED / HUB_DISCONNECTED：fail-closed 阻断
      const code = err?.code ?? 'ERROR';
      throw new Error(`AgentGuard 许可请求失败（${code}，fail-closed）：${String(err)}`);
    }

    if (perm.decision === 'allow') return next();

    if (perm.decision === 'deny' || perm.decision === 'cancel') {
      throw new Error(`AgentGuard 熔断：${perm.reason}`);
    }

    if (perm.decision === 'ask') {
      // 追加授权闭环：申请 → 用户确认 → 重放裁决（taskId 已在执行前 await 得到）
      let authId;
      try {
        authId = await rest.createAuthorization(taskId, {
          path,
          sessionId,
          operation,
          source: 'agent_suggestion',
          reason: perm.reason,
        });
      } catch (err) {
        throw new Error(`AgentGuard 追加授权失败：${String(err)}`);
      }
      const answer = await escalate({
        task_id: taskId,
        path,
        operation,
        reason: perm.reason,
      });
      if (answer === 'confirm') {
        await rest.confirmAuthorization(taskId, authId, 'confirm', 'op');
        const replay = await hub.requestPermit({
          sessionId,
          tool,
          path,
          operation,
          args: exec?.arguments,
          timeoutMs,
          signal: exec?.signal,
        });
        if (replay.decision === 'allow') return next();
        throw new Error(`AgentGuard 重放裁决未放行：${replay.reason}`);
      }
      await rest.confirmAuthorization(taskId, authId, 'reject', '');
      throw new Error(`AgentGuard 授权被拒绝：${perm.reason}`);
    }

    // 未知决策：fail-closed 阻断
    throw new Error(`AgentGuard 未知许可决策：${String(perm.decision)}`);
  };

  const dispose = ctx.on('tools/pre-execute', listener);
  log('info', '[intercept] B 档拦截已装配（read/write 执行前 await permit）');
  return { dispose };
}