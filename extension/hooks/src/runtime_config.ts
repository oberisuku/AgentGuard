import { createHash } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { hostname } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';

export function loadBuildVersion(): string {
  try {
    return JSON.parse(readFileSync(new URL('./build-info.json', import.meta.url), 'utf8')).build;
  } catch {
    return 'unverified-build';
  }
}

export function loadRuntimeConfig(ctx: { worktree?: string; directory?: string } = {}) {
  const workspace = resolve(ctx.worktree || ctx.directory || process.cwd());
  const configPath = process.env.AGENTGUARD_CONFIG || join(workspace, '.agentguard.json');
  let file: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(readFileSync(configPath, 'utf8'));
    if (typeof value !== 'object' || value === null || Array.isArray(value)) {
      throw new Error('配置必须是 JSON 对象');
    }
    file = value as Record<string, unknown>;
  } catch (error) {
    if (process.env.AGENTGUARD_CONFIG || (error as NodeJS.ErrnoException).code !== 'ENOENT') {
      throw new Error(`AgentGuard 无法读取配置 ${configPath}: ${String(error)}`);
    }
  }
  const value = (key: string) => typeof file[key] === 'string' ? (file[key] as string).trim() : '';
  const root = process.env.AGENTGUARD_WORKSPACE_ROOT?.trim() || value('workspaceRoot') || workspace;
  if (!isAbsolute(root)) throw new Error('AgentGuard workspaceRoot 必须是绝对路径');
  const workspaceRoot = realpathSync.native(root);
  const host = hostname();
  const clientOs: 'windows' | 'posix' = process.platform === 'win32' ? 'windows' : 'posix';
  const key = createHash('sha256').update(JSON.stringify([host,
    clientOs === 'windows' ? workspaceRoot.toLowerCase() : workspaceRoot])).digest('hex').slice(0, 20);
  const sessionId = process.env.AGENTGUARD_SESSION?.trim() || value('sessionId') || `codearts-${key}`;
  const taskId = process.env.AGENTGUARD_TASK?.trim() || value('taskId');
  const token = process.env.AGENTGUARD_EXEC_TOKEN || process.env.AGENTGUARD_TOKEN || 'dev-token-change-me';
  const base = new URL(process.env.AGENTGUARD_URL || value('hubUrl') || 'http://127.0.0.1:8080');
  if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password || base.search || base.hash) {
    throw new Error('AgentGuard hubUrl 必须是无凭证的 HTTP(S) URL');
  }
  const baseUrl = base.href.replace(/\/$/, '');
  const ws = new URL(process.env.AGENTGUARD_WS || `${baseUrl}/ws/agent`);
  if (!process.env.AGENTGUARD_WS) ws.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:';
  if (!['ws:', 'wss:'].includes(ws.protocol)) throw new Error('AgentGuard WS URL 必须使用 ws 或 wss');
  ws.searchParams.set('token', token);
  const conversationTitle = (process.env.AGENTGUARD_CONVERSATION_TITLE?.trim() || value('conversationTitle')).slice(0, 160);
  return { sessionId, taskId, conversationTitle, workspaceRoot, host, clientOs, token, baseUrl, wsUrl: ws.href };
}
