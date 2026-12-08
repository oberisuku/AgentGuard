/**
 * AgentGuard Hook 插件（CodeArts / OpenCode Plugin 格式）。
 *
 * 官方 Hook 要点：导出 `async ({...}) => ({ "事件名": async (input, output) => {...} })`；
 * 加载于 `./.codeartsdoer/plugin`，依赖 `./.codeartsdoer/package.json`；不支持热加载，改后重启 IDE。
 *
 * 2026-12-04 修正（接通 CodeArts 真实执行链路）：
 *  - 受支持的文件读/写操作（read/write）纳入执行前拦截，await permit 带 operation。
 *  - 命令类工具继续走 L4 危险检测路径（无 operation）；glob/list 等仅观测不拦截。
 *  - 会话建立时通过 REST 绑定任务；ask 命中走「追加授权 → 用户确认 → 重放裁决」闭环（替换直接 throw）。
 *  - permit 超时兜底 fail-closed（Hub 不可达/超时默认阻断）。
 */
import { readSync } from 'node:fs';
import { HubClient, type HubEvent } from './hub_client.js';
import { RestClient, restBaseUrl, restToken } from './rest_client.js';

const TOKEN = process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me';

function wsUrl(): string {
  if (process.env.AGENTGUARD_WS) return process.env.AGENTGUARD_WS;
  const base = process.env.AGENTGUARD_URL ?? 'http://127.0.0.1:8080';
  const u = base.replace(/^http/, 'ws').replace(/\/$/, '');
  return `${u}/ws/agent?token=${encodeURIComponent(TOKEN)}`;
}

function sid(inputSession?: string): string {
  return inputSession ?? process.env.AGENTGUARD_SESSION ?? `codearts-${Date.now()}`;
}

let client: HubClient | null = null;
let clientSessionId = '';
function hub(): HubClient {
  if (!client) {
    clientSessionId = sid();
    client = new HubClient({
      url: wsUrl(),
      agent: 'codearts',
      sessionId: clientSessionId,
      onInstruction: (ins) => console.warn('[AgentGuard] 控制指令:', ins.action, ins.args),
    });
    client.connect();
  }
  return client;
}

// 命令执行类工具：只有这些才做"命令分词"危险检测。
const COMMAND_TOOLS = new Set([
  'bash', 'shell', 'command', 'terminal', 'pwsh', 'powershell', 'exec', 'run', 'execute', 'sh',
]);
// 文件写/编辑/删除类工具：申请许可（删除类由 L4 blocked_tools 拦，写类查敏感路径）。
const WRITE_TOOLS = new Set([
  'write', 'edit', 'editfile', 'writefile', 'createfile', 'patch', 'applypatch',
  'multiedit', 'notebookedit', 'deletefile', 'delete', 'delete_file', 'removefile', 'remove_file',
]);
// 文件读类工具：与写类互补，纳入执行前拦截（operation='read'）。
const READ_TOOLS = new Set([
  'read', 'readfile', 'read_file', 'get_file', 'getfile', 'open', 'cat', 'view', 'preview',
]);
// 危险命令 token（**精确匹配**，不做子串，避免 format→rm、model→del 误判）。
const DANGER_TOKENS = new Set([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shutdown', 'reboot',
  'remove-item', 'invoke-webrequest', 'curl', 'wget',
]);

/** 判定工具是否属受支持的文件读写操作；命令类/观测类返回 null。 */
function resolveOperation(tool: string): 'read' | 'write' | null {
  const tl = tool.toLowerCase();
  if (READ_TOOLS.has(tl)) return 'read';
  if (WRITE_TOOLS.has(tl)) return 'write';
  return null;
}

/** 从工具参数里尽力取"文件路径"（不同工具字段名可能不同）。 */
function extractPath(args: any): string {
  if (!args || typeof args !== 'object') return '';
  for (const k of ['filePath', 'filepath', 'path', 'file', 'target', 'filename']) {
    if (typeof args[k] === 'string') return args[k];
  }
  return '';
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
  if (!COMMAND_TOOLS.has(tool.toLowerCase())) return { destructive: false, riskTokens: [] };
  const text = commandText(args);
  const tokens = text.toLowerCase().split(/[\s;|&"'`()]+/).filter(Boolean);
  const hit = [...new Set(tokens.filter((t) => DANGER_TOKENS.has(t)))];
  const destructive = tokens.some((t) => t === 'rm' || t === 'del' || t === 'remove-item')
    && tokens.some((t) => t === '-rf' || t === '-r' || t === '/s' || t === '-recurse');
  return { destructive, riskTokens: hit };
}

function mkEvent(type: HubEvent['type'], payload: Record<string, unknown>, sessionID?: string): HubEvent {
  return { session_id: sid(sessionID), agent: 'codearts', type, timestamp: Date.now() / 1000, payload };
}

// ---- 会话绑定 + 追加授权（ask 闭环）----

let rest: RestClient | null = null;
function restClient(): RestClient {
  if (!rest) {
    rest = new RestClient({ baseUrl: restBaseUrl(), token: restToken() });
  }
  return rest;
}

/** 任务标识：宿主会话上下文 > 环境变量 AGENTGUARD_TASK > 缺省不绑定。 */
function configuredTaskId(): string {
  return process.env.AGENTGUARD_TASK ?? '';
}

// 会话 -> task_id 映射缓存（供 ask 编排取用）
const boundSessions = new Map<string, string>();

/** 会话建立时发起任务绑定（幂等；失败保持未绑定不阻断）。 */
async function ensureBound(sessionID?: string): Promise<string> {
  const effective = sessionID ?? clientSessionId;
  if (!effective) return '';
  const cached = boundSessions.get(effective);
  if (cached !== undefined) return cached;
  const tid = configuredTaskId();
  if (!tid) {
    boundSessions.set(effective, '');
    return '';
  }
  const res = await restClient().bindSession(effective, tid);
  if (res.ok !== true) {
    console.error('[AgentGuard] 会话绑定失败：', { session: effective, task: tid });
    throw new Error(`AgentGuard 会话绑定失败（task=${tid}）`);
  }
  boundSessions.set(effective, tid);
  return tid;
}

/** 追加授权审批交互抽象；精确宿主审批 API 待实测确认。 */
interface EscalationRequest {
  task_id: string;
  path: string;
  operation: string;
  reason: string;
}
interface EscalationPrompt {
  request(req: EscalationRequest): Promise<'confirm' | 'reject'>;
}

/** 阻塞等待 stdin 输入的最小实现（fail-closed：无 TTY 时默认拒绝）。 */
function promptLine(prompt: string): string {
  process.stderr.write(prompt);
  if (!process.stdin.isTTY) {
    process.stderr.write('[AgentGuard] stdin 非 TTY，无法交互，默认拒绝（fail-closed）\n');
    return '';
  }
  const buf = Buffer.alloc(1024);
  try {
    // position 传 null：从 stdin 当前位置读（5 参重载，修复 TS2575）
    const n = readSync(0, buf, 0, buf.length, null);
    return buf.toString('utf8', 0, n).trim();
  } catch (e) {
    // EAGAIN / EOF 等读失败一律按拒绝处理（fail-closed）
    process.stderr.write(`[AgentGuard] 读取 stdin 失败，默认拒绝（fail-closed）：${e}\n`);
    return '';
  }
}

let escalation: EscalationPrompt = {
  async request(req: EscalationRequest): Promise<'confirm' | 'reject'> {
    const answer = promptLine(
      `[AgentGuard] 追加授权：task=${req.task_id} path=${req.path} op=${req.operation} reason=${req.reason}\n` +
      '确认放行？(y/n): ',
    );
    return answer.toLowerCase().startsWith('y') ? 'confirm' : 'reject';
  },
};

/** ask 命中：走「申请 → 用户确认 → 重放裁决」闭环（替换直接 throw）。 */
async function escalateAsk(
  h: HubClient,
  ctx: { tool: string; path: string; operation: 'read' | 'write'; reason: string; sessionID?: string },
): Promise<void> {
  const tid = await ensureBound(ctx.sessionID);
  if (!tid) {
    throw new Error(`AgentGuard 需人工确认但未绑定任务：${ctx.reason}`);
  }
  let authId: number;
  try {
    authId = await restClient().createAuthorization(tid, {
      path: ctx.path, sessionId: ctx.sessionID, operation: ctx.operation,
      source: 'agent_suggestion', reason: ctx.reason,
    });
  } catch (e) {
    throw new Error(`AgentGuard 追加授权失败：${e}`);
  }
  const answer = await escalation.request({
    task_id: tid, path: ctx.path, operation: ctx.operation, reason: ctx.reason,
  });
  if (answer === 'confirm') {
    await restClient().confirmAuthorization(tid, authId, 'confirm', 'op');
    const replay = await h.permit({
      tool: ctx.tool, path: ctx.path, operation: ctx.operation,
      sessionId: ctx.sessionID, timeoutMs: 8000,
    });
    if (replay.decision === 'allow') return;
    throw new Error(`AgentGuard 重放裁决未放行：${replay.reason}`);
  }
  await restClient().confirmAuthorization(tid, authId, 'reject', '');
  throw new Error(`AgentGuard 授权被拒绝：${ctx.reason}`);
}

export const AgentGuardPlugin = async (_ctx: unknown) => {
  const h = hub();
  return {
    'tool.execute.before': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool: string = typeof rawTool === 'string'
        ? rawTool
        : (rawTool?.name ?? rawTool?.id ?? 'unknown');
      const tl = tool.toLowerCase();
      const path = extractPath(output?.args);
      const risk = detectRisk(tool, output?.args);

      // A 档：无论是否拦截都上报一条 tool_pre_execute
      h.event(mkEvent('tool_pre_execute',
        { tool, path, destructive: risk.destructive, risk_tokens: risk.riskTokens }, input?.sessionID));

      // 诊断：确认 CodeArts 真实工具名与参数键（便于定位逃逸路径）
      try {
        console.warn('[AgentGuard] before tool=', tool, 'argsKeys=', Object.keys(output?.args ?? {}), 'path=', path);
      } catch { /* 忽略 */ }

      const op = resolveOperation(tool);

      // 受支持的读/写文件操作：await permit 带 operation（无损暂停点）
      if (op !== null) {
        // 首次文件操作前确保会话已绑定任务（失败抛错，fail-closed，不进入未绑定放行）
        await ensureBound(input?.sessionID);
        const perm = await h.permit({
          tool, path, operation: op, sessionId: input?.sessionID, timeoutMs: 8000,
        });
        if (perm.decision === 'deny' || perm.decision === 'cancel') {
          throw new Error(`AgentGuard 熔断：${perm.reason}`);
        }
        if (perm.decision === 'ask') {
          await escalateAsk(h, {
            tool, path, operation: op, reason: perm.reason, sessionID: input?.sessionID,
          });
        }
        return;
      }

      // 命令类工具：继续走既有 L4 危险检测路径（无 operation）
      if (COMMAND_TOOLS.has(tl)) {
        const perm = await h.permit({
          tool, path, destructive: risk.destructive, riskTokens: risk.riskTokens,
          sessionId: input?.sessionID, timeoutMs: 8000,
        });
        if (perm.decision === 'deny' || perm.decision === 'cancel') {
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
      const perm = await h.permit({ tool, sessionId: input?.sessionID, timeoutMs: 8000 });
      output.status = perm.decision === 'deny' ? 'deny' : perm.decision === 'ask' ? 'ask' : 'allow';
    },

    'tool.execute.after': async (input: any, output: any) => {
      const rawTool = input?.tool;
      const tool = typeof rawTool === 'string' ? rawTool : (rawTool?.name ?? 'unknown');
      h.event(mkEvent('tool_result', { tool, ok: true }, input?.sessionID));
    },

    'chat.message': async (input: any, output: any) => {
      const m = output?.message ?? {};
      const content = typeof m.content === 'string' ? m.content : JSON.stringify(m.content ?? '');
      h.event(mkEvent('message_added',
        { message: { role: m.role ?? 'user', content, timestamp: Date.now() / 1000 } }, input?.sessionID));
    },

    'experimental.chat.messages.transform': async (input: any, output: any) => {
      const msgs: any[] = output?.messages ?? [];
      for (const item of msgs) {
        const info = item?.info ?? {};
        const parts: any[] = item?.parts ?? [];
        const content = parts.map((p) => (p?.text ?? '')).join('');
        if (!content) continue;
        h.event(mkEvent('message_added',
          { message: { role: info?.role ?? 'assistant', content, timestamp: Date.now() / 1000 } }, input?.sessionID));
      }
    },
  };
};