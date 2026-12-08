/**
 * AgentGuard Hook 插件（CodeArts / OpenCode Plugin 格式）。
 *
 * 官方 Hook 要点：导出 `async ({...}) => ({ "事件名": async (input, output) => {...} })`；
 * 加载于 `./.codeartsdoer/plugin`，依赖 `./.codeartsdoer/package.json`；不支持热加载，改后重启 IDE。
 *
 * 2026-12-04 修正（接通 CodeArts 真实执行链路）：
 *  - 受支持的文件读/写操作（read/write）纳入执行前拦截，await permit 带 operation。
 *  - 命令类工具继续走 L4 危险检测路径（无 operation）；glob/list 等仅观测不拦截。
 *  - 首个文件操作前通过 REST 绑定任务；ask 创建待审批申请，由操作者确认后重试。
 *  - permit 超时兜底 fail-closed（Hub 不可达/超时默认阻断）。
 */
import { createHash } from 'node:crypto';
import { HubClient, type HubEvent } from './hub_client.js';
import { RestClient } from './rest_client.js';
import { loadBuildVersion, loadRuntimeConfig } from './runtime_config.js';
import {
  E_EMPTY_PATH,
  extractFilePath,
  isCommandTool,
  shouldRequestPermit,
  resolveOperation,
} from './path_args.js';
import { MessageDeduper, identityOf } from './message_identity.js';
import { authorizeFileCall, finishFileCall } from './tool_call_once.js';

// 危险命令 token（**精确匹配**，不做子串，避免 format→rm、model→del 误判）。
const DANGER_TOKENS = new Set([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shutdown', 'reboot',
  'remove-item', 'invoke-webrequest', 'curl', 'wget',
]);

// F-007：客户端消息去重（有界 LRU）。chat.message 与 transform 共用，
// 避免 transform 每轮把整段历史重复上报。
const messageDeduper = new MessageDeduper(1024);
const BUILD_VERSION = loadBuildVersion();

/** 从工具参数里尽力取"文件路径"（统一委托给纯函数，保证各钩子口径一致）。 */
function extractPath(args: any): string {
  return extractFilePath(args);
}

/** 从工具参数里尽力取"命令串"。 */
function commandText(args: any): string {
  if (typeof args === 'string') return args;
  if (!args || typeof args !== 'object') return '';
  for (const k of ['command', 'cmd', 'script', 'shell', 'input', 'text']) {
    if (typeof args[k] === 'string') return args[k];
  }
  return '';
}

/** 只在命令类工具上、按命令分词精确匹配来判风险。 */
function detectRisk(tool: string, args: any): { destructive: boolean; riskTokens: string[] } {
  if (!isCommandTool(tool)) return { destructive: false, riskTokens: [] };
  const text = commandText(args);
  const tokens = text.toLowerCase().split(/[\s;|&"'`()]+/).filter(Boolean);
  const hit = [...new Set(tokens.filter((t) => DANGER_TOKENS.has(t)))];
  const destructive = tokens.some((t) => t === 'rm' || t === 'del' || t === 'remove-item')
    && tokens.some((t) => t === '-rf' || t === '-r' || t === '/s' || t === '-recurse');
  return { destructive, riskTokens: hit };
}

export const AgentGuardPlugin = async (ctx: { worktree?: string; directory?: string } = {}) => {
  const config = loadRuntimeConfig(ctx);
  const { sessionId, taskId } = config;
  const permitScope = createHash('sha256').update(JSON.stringify([
    config.baseUrl, config.wsUrl, config.workspaceRoot, sessionId, taskId,
  ])).digest('hex');
  const context = { client_os: config.clientOs, workspace_root: config.workspaceRoot, host: config.host };
  const h = new HubClient({ url: config.wsUrl, agent: 'codearts', sessionId,
    pluginVersion: BUILD_VERSION, context });
  const rest = new RestClient({ baseUrl: config.baseUrl, token: config.token });
  h.connect();

  function mkEvent(type: HubEvent['type'], payload: Record<string, unknown>): HubEvent {
    return { session_id: sessionId, agent: 'codearts', type, timestamp: Date.now() / 1000, payload };
  }

  let binding: Promise<void> | undefined;
  function ensureBound(): Promise<void> {
    if (!taskId) throw new Error('AgentGuard 未配置任务，请设置 taskId 或 AGENTGUARD_TASK');
    binding ??= rest.bindSession(sessionId, taskId, context).then(() => undefined).catch((error) => {
      binding = undefined;
      throw error;
    });
    return binding;
  }

  async function requestApproval(path: string, operation: 'read' | 'write', reason: string): Promise<never> {
    const authId = await rest.createAuthorization(taskId, {
      path, sessionId, operation, reason, ...context,
    });
    throw new Error(`AgentGuard 等待用户审批。任务 ${taskId}，会话 ${sessionId}，申请 #${authId}。请在管理终端审批后重试。`);
  }

  console.info(`[AgentGuard] build=${BUILD_VERSION} session=${sessionId} task=${taskId || '(未配置)'}`);
  return {
    'tool.execute.before': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string'
        ? rawTool
        : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      const args = output?.args ?? input?.args;
      const path = extractPath(args);
      const risk = detectRisk(tool, args);

      const op = resolveOperation(tool);

      // 受支持的读/写文件操作：await permit 带 operation（无损暂停点）
      if (op !== null) {
        // F-018：受支持文件工具缺路径 → 上报 path_missing 并拒绝，不发送空路径 permit。
        if (!shouldRequestPermit(tool, path)) {
          h.event(mkEvent('tool_pre_execute',
            { tool, path: '', path_missing: true, operation: op }));
          throw new Error(`AgentGuard 熔断：${E_EMPTY_PATH}，无法确定文件路径`);
        }
        return authorizeFileCall(permitScope, input, tool, args, async () => {
          await ensureBound();
          h.event(mkEvent('tool_pre_execute', { tool, path, operation: op, ...context,
            ...(typeof input?.callID === 'string' ? { call_id: input.callID } : {}) }));
          const perm = await h.permit({ tool, path, operation: op, timeoutMs: 8000 });
          if (perm.decision === 'ask') await requestApproval(path, op, perm.reason);
          if (perm.decision !== 'allow') throw new Error(`AgentGuard 熔断：${perm.reason}`);
        });
      }

      h.event(mkEvent('tool_pre_execute',
        { tool, path, destructive: risk.destructive, risk_tokens: risk.riskTokens }));
      // 命令类工具：继续走既有 L4 危险检测路径（无 operation）
      if (isCommandTool(tool)) {
        const perm = await h.permit({
          tool, path, destructive: risk.destructive, riskTokens: risk.riskTokens,
          timeoutMs: 8000,
        });
        if (perm.decision !== 'allow' && perm.decision !== 'ask') {
          throw new Error(`AgentGuard 熔断：${perm.reason}`);
        }
        if (perm.decision === 'ask') {
          throw new Error(`AgentGuard 需人工确认：${perm.reason}`);
        }
      }
      // 其余（glob/list 等观测类工具）：仅观测，不拦截
    },

    'permission.ask': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? 'permission');
      // 文件许可统一在 tool.execute.before 裁决，避免宿主两个钩子各消费一次授权。
      if (!isCommandTool(tool)) return;
      const perm = await h.permit({ tool, timeoutMs: 8000 });
      output.status = perm.decision === 'allow' ? 'allow' : perm.decision === 'ask' ? 'ask' : 'deny';
    },

    'tool.execute.after': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      finishFileCall(permitScope, input, tool);
      h.event(mkEvent('tool_result', { tool, ok: true,
        ...(typeof input?.callID === 'string' ? { call_id: input.callID } : {}) }));
    },

    'chat.message': async (input: any, output: any) => {
      const m = output?.message ?? {};
      const parts: any[] = m?.parts ?? [];
      const content = typeof m.content === 'string'
        ? m.content
        : parts.map((p) => (p?.text ?? '')).join('');
      if (!content) return;
      const timestamp = typeof m.timestamp === 'number'
        ? m.timestamp
        : Date.now() / 1000;
      const id = identityOf(
        { id: m.id, role: m.role, content, timestamp }, timestamp);
      if (!messageDeduper.shouldSend(id)) return;
      h.event(mkEvent('message_added', {
        message: { role: m.role ?? 'user', content, timestamp },
        message_id: id,
      }));
    },

    'experimental.chat.messages.transform': async (input: any, output: any) => {
      const msgs: any[] = output?.messages ?? [];
      for (const item of msgs) {
        const info = item?.info ?? {};
        const parts: any[] = item?.parts ?? [];
        const content = parts.map((p) => (p?.text ?? '')).join('');
        if (!content) continue;
        const timestamp = typeof info?.timestamp === 'number'
          ? info.timestamp
          : (typeof item?.timestamp === 'number'
            ? item.timestamp
            : Date.now() / 1000);
        const id = identityOf({
          id: info?.id ?? item?.id,
          role: info?.role,
          content,
          timestamp,
        }, timestamp);
        // 只发没见过的消息；已发过的历史不重复追加。
        if (!messageDeduper.shouldSend(id)) continue;
        h.event(mkEvent('message_added', {
          message: { role: info?.role ?? 'assistant', content, timestamp },
          message_id: id,
        }));
      }
    },
  };
};
