/**
 * B 档（拦截）：在 `tools/pre-execute` waterfall 中 `await requestPermit(...)`，
 * deny 阻断、ask 走追加授权闭环；不污染 A 档观测语义（design D3）。
 *
 * 与 A 档 observability.js 的区别：
 *   - observability.js 的 `tools/pre-execute` 永远 `return next()`（只观测）；
 *   - 本监听器在**受支持的文件读写工具**上 await permit，deny/超时/拒绝时**不 next()**，
 *     从而真正阻断工具执行（文件不落地）。
 *
 * 本文件承载的 R-1 修复项：
 *   - **D-02**：文件类 permit 必填 `operation`（read/write）与 `path`；缺 `path` 时
 *     **不发送空 path permit**，本地直接拒绝（事件侧由 observability 报 `path_missing=true`）。
 *   - **D-06**（D-6 裁决 A2）：命令类工具按**工具名**纳入 B 档——`guardCommands=false`
 *     （默认）时完全放行；开启后只有 `commandGuardList` 名单内的工具请求许可，
 *     名单外直接放行。**不按命令内容判定**，也不宣称"命令级/系统调用级"拦截。
 *   - **绑定校验改为显式开关**（`requireBinding`，默认 false）：任务绑定的权威判定在
 *     Hub（未绑定 → deny + 原因），插件不自行发明拒绝——上一版无条件本地拒绝会让
 *     **未配置 taskId 的正常会话所有文件操作都失败**（2026-12-08 实测事故，见 COLLAB_LOG）。
 */

import { readSync } from 'node:fs';

import { DEFAULT_COMMAND_TOOLS, EVENT_TYPE, isCommandTool } from '../protocol.js';
import { extractPath, resolveOperation } from './observability.js';

/**
 * 危险命令特征词（只做**分类**，命中结果以布尔/列表上报，**不上报命令原文**）。
 * 与 `extension/rules/agentguard.yaml` 的 `dangerous_tokens` 保持同源语义。
 */
export const RISK_TOKENS = Object.freeze([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shred',
  'curl', 'wget', 'scp', 'sftp', 'ssh', 'nc', 'ncat', 'netcat', 'telnet',
  'chmod', 'chown', 'chgrp', 'sudo', 'su', 'runas', 'icacls', 'takeown',
  'iptables', 'netsh', 'reg', 'regedit', 'taskkill', 'kill', 'pkill',
  'shutdown', 'reboot', 'halt', 'poweroff',
]);

/** 命令串可能出现的参数键（不同工具有不同命名）。 */
const COMMAND_KEYS = ['command', 'cmd', 'script', 'commandLine', 'command_line', 'input'];

/**
 * 从命令类工具的参数里取命令串（仅本地分析，绝不上报原文）。
 * @param {Record<string, unknown> | undefined} args
 * @returns {string}
 */
export function extractCommand(args) {
  if (!args || typeof args !== 'object') return '';
  for (const key of COMMAND_KEYS) {
    const v = /** @type {any} */ (args)[key];
    if (typeof v === 'string' && v.trim()) return v;
  }
  return '';
}

/**
 * 命令风险分类：返回命中的危险 token 与 `destructive` 标志。
 *
 * 这是 OQ-11「方案 b」的落地：只在本地分词，向上**只报结论**（不含命令原文），
 * 由 Hub 的 `dangerous_tokens` 规则做判定。
 *
 * @param {Record<string, unknown> | undefined} args
 * @returns {{destructive: boolean, riskTokens: string[]}}
 */
export function analyzeCommand(args) {
  const text = extractCommand(args);
  if (!text) return { destructive: false, riskTokens: [] };
  // 按空白与常见 shell 分隔符切分，去引号与路径前缀后比对特征词
  const words = text
    .split(/[\s;|&()<>]+/)
    .map((w) => w.replace(/^["']+|["']+$/g, '').split(/[\\/]/).pop() ?? '')
    .map((w) => w.toLowerCase())
    .filter(Boolean);
  const hits = [...new Set(words.filter((w) => RISK_TOKENS.includes(w)))];
  return { destructive: hits.length > 0, riskTokens: hits };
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
 * @param {(sessionId: string) => Promise<string>} [opts.ensureBoundOf] 返回会话绑定的 taskId（空=未绑定）
 * @param {boolean} [opts.requireBinding] 是否要求本地绑定成功才放行（默认 false：交由 Hub 裁决）
 * @param {boolean} [opts.guardCommands]  是否把命令类工具纳入 B 档（默认 false，D-6 已决 A2）
 * @param {readonly string[]} [opts.commandGuardList] 命令工具名单（D-6：工具名级、可配置）
 * @param {number} [opts.timeoutMs]       许可请求超时（0 = 无限期，默认 8000）
 * @param {(req: object) => Promise<'confirm'|'reject'>} [opts.escalate] 追加授权审批交互
 * @param {(type: string, payload: object, agent: any) => void} [opts.reportEvent]
 *        事件上报回调（复用 A 档通道，用于 `approval_asked` / `approval_decided`）
 * @returns {{dispose: () => void}}
 */
export function installIntercept(ctx, hub, rest, opts = {}) {
  const log = opts.logger ?? (() => {});
  const sessionIdOf = opts.sessionIdOf ?? (() => '');
  const ensureBoundOf = opts.ensureBoundOf ?? (async () => '');
  const escalate = opts.escalate ?? defaultEscalate;
  const reportEvent = opts.reportEvent ?? (() => {});
  const timeoutMs = opts.timeoutMs ?? 8000;
  const guardCommands = opts.guardCommands === true;
  const commandGuardList = Array.isArray(opts.commandGuardList) && opts.commandGuardList.length > 0
    ? opts.commandGuardList
    : DEFAULT_COMMAND_TOOLS;
  const requireBinding = opts.requireBinding === true;

  /**
   * 发一次许可并归一化结果。
   * @returns {Promise<{decision: string, reason: string, errorCode: string|null}>}
   */
  const askPermit = async ({ sessionId, tool, path, operation, args, signal, destructive, riskTokens }) => {
    try {
      return await hub.requestPermit({
        sessionId,
        tool,
        path,
        operation,
        args,
        timeoutMs,
        signal,
        destructive,
        riskTokens,
      });
    } catch (err) {
      // HUB_OFFLINE / TIMEOUT / ABORTED / HUB_DISCONNECTED：fail-closed 阻断
      const code = err?.code ?? 'ERROR';
      throw new Error(`AgentGuard 许可请求失败（${code}，fail-closed）：${String(err)}`);
    }
  };

  const listener = async (exec, next) => {
    const tool = exec?.name ?? 'unknown';
    const sessionId = sessionIdOf(exec?.agent) || String(exec?.agent?.id ?? '');
    const args = exec?.arguments;
    const signal = exec?.signal;

    // ---- 命令类：D-6 裁决 A2——**只按工具名**判定，名单可配置 ---------------
    if (isCommandTool(tool, commandGuardList)) {
      // guardCommands=false（默认）时完全放行，不请求许可、不宣称拦截
      if (!guardCommands) return next();
      // 名单内：按工具名请求许可（**不传 path/operation，也不按命令内容判定**）
      const perm = await askPermit({ sessionId, tool, args, signal });
      return applyDecision(perm, { sessionId, tool, path: '', operation: null, args, signal, next });
    }

    // ---- 文件类：D-02 必须有 operation + path ------------------------------
    const operation = resolveOperation(tool);
    if (!operation) return next();

    const path = extractPath(args) ?? '';
    if (!path) {
      // F-018：不发空 path permit；本地拒绝（事件侧已由 observability 报 path_missing）
      log('warn', `[intercept] ${tool} 缺少路径参数，按 fail-closed 本地拒绝`);
      throw new Error('AgentGuard 拒绝：无法确定操作路径（path 缺失，fail-closed）');
    }

    // 绑定校验：默认交给 Hub；只有显式 requireBinding 才在本地强制
    if (requireBinding) {
      const taskId = await ensureBoundOf(sessionId);
      if (!taskId) {
        throw new Error('AgentGuard 会话未绑定任务（requireBinding=true，fail-closed），拒绝文件操作');
      }
    }

    const perm = await askPermit({ sessionId, tool, path, operation, args, signal });
    return applyDecision(perm, { sessionId, tool, path, operation, args, signal, next });
  };

  /**
   * 把许可决策落到 DSH 的 waterfall 语义上：allow/deny/cancel/ask 四种。
   * `ask` 走「申请追加授权 → 人工确认 → 重放裁决」的闭环。
   */
  const applyDecision = async (perm, { sessionId, tool, path, operation, args, signal, next }) => {
    if (perm.decision === 'allow') {
      reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
        decision: 'allow', tool, by: 'hub', ...(path ? { path } : {}),
      }, undefined);
      return next();
    }

    if (perm.decision === 'deny' || perm.decision === 'cancel') {
      throw new Error(`AgentGuard 熔断：${perm.reason}`);
    }

    if (perm.decision === 'ask') {
      // 追加授权闭环：申请 → 用户确认 → 重放裁决
      reportEvent(EVENT_TYPE.APPROVAL_ASKED, {
        tool, reason: perm.reason, ...(path ? { path } : {}), ...(operation ? { operation } : {}),
      }, undefined);

      const taskId = await ensureBoundOf(sessionId);
      if (!taskId) {
        throw new Error(`AgentGuard 需要人工授权，但会话未绑定任务，无法申请追加授权：${perm.reason}`);
      }
      let authId;
      try {
        authId = await rest.createAuthorization(taskId, {
          path,
          sessionId,
          ...(operation ? { operation } : {}),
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
        // D-13：确认必须成功才允许执行；失败（网络/超时/非 2xx）→ **保持拒绝**
        const confirmed = await rest.confirmAuthorization(taskId, authId, 'confirm', 'op');
        if (!confirmed.ok) {
          reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
            decision: 'deny',
            tool,
            by: 'confirm_failed',
            error_code: confirmed.error_code,
            reason: confirmed.reason,
            ...(path ? { path } : {}),
          }, undefined);
          const err = new Error(
            `AgentGuard 授权确认失败（${confirmed.error_code}，工具未执行）：${confirmed.reason}`,
          );
          err.code = confirmed.error_code;
          throw err;
        }
        const replay = await askPermit({ sessionId, tool, path, operation, args, signal });
        if (replay.decision === 'allow') {
          reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
            decision: 'allow', tool, by: 'user', ...(path ? { path } : {}),
          }, undefined);
          return next();
        }
        throw new Error(`AgentGuard 重放裁决未放行：${replay.reason}`);
      }
      const rejected = await rest.confirmAuthorization(taskId, authId, 'reject', '');
      reportEvent(EVENT_TYPE.APPROVAL_DECIDED, {
        decision: 'reject',
        tool,
        by: rejected.ok ? 'user' : 'confirm_failed',
        ...(rejected.ok ? {} : { error_code: rejected.error_code, reason: rejected.reason }),
        ...(path ? { path } : {}),
      }, undefined);
      throw new Error(`AgentGuard 授权被拒绝：${perm.reason}`);
    }

    // 未知决策：fail-closed 阻断
    throw new Error(`AgentGuard 未知许可决策：${String(perm.decision)}`);
  };

  const dispose = ctx.on('tools/pre-execute', listener);
  log(
    'info',
    `[intercept] B 档已装配（文件工具拦截=on，命令工具拦截=${guardCommands ? 'on' : 'off'}`
    + `，命令名单=[${commandGuardList.join(',')}]，requireBinding=${requireBinding}）`,
  );
  return { dispose };
}
