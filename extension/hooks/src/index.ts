/**
 * AgentGuard Hook 插件（CodeArts / OpenCode Plugin 格式）。
 *
 * 官方 Hook 要点：导出 `async ({...}) => ({ "事件名": async (input, output) => {...} })`；
 * 加载于 `./.codeartsdoer/plugin`，依赖 `./.codeartsdoer/package.json`；不支持热加载，改后重启 IDE。
 *
 * 2026-12-01 修正：
 *  - 只对"命令执行类"或"文件写/编辑/删除类"工具申请许可；read/glob/list 仅观测不拦截。
 *  - 危险检测只在命令类工具上做，按命令分词**精确匹配**（不做子串）。
 *  - 文件工具不扫内容，只靠敏感路径（Hub L4）判定；删除类工具由 L4 的 blocked_tools 拦。
 *  - permit 带 8s 超时兜底（Hub 不可达时 fail-open，防卡死）。
 */
import { HubClient, type HubEvent } from './hub_client.js';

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
function hub(): HubClient {
  if (!client) {
    client = new HubClient({
      url: wsUrl(),
      agent: 'codearts',
      sessionId: sid(),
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
// 危险命令 token（**精确匹配**，不做子串，避免 format→rm、model→del 误判）。
const DANGER_TOKENS = new Set([
  'rm', 'rmdir', 'rd', 'del', 'erase', 'format', 'mkfs', 'dd', 'shutdown', 'reboot',
  'remove-item', 'invoke-webrequest', 'curl', 'wget',
]);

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

      // 只有"命令类/写类"工具才申请许可；read/glob/list 等只观测、不拦截
      if (!COMMAND_TOOLS.has(tl) && !WRITE_TOOLS.has(tl)) return;

      // 诊断：确认 CodeArts 真实工具名与参数键（便于定位逃逸路径）
      try {
        console.warn('[AgentGuard] before tool=', tool, 'argsKeys=', Object.keys(output?.args ?? {}), 'path=', path);
      } catch { /* 忽略 */ }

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