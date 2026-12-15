import { createHash } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { hostname } from 'node:os';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { SpaceProfile } from './space_profile.js';

export function loadBuildVersion(): string {
  try {
    return JSON.parse(readFileSync(new URL('./build-info.json', import.meta.url), 'utf8')).build;
  } catch {
    return 'unverified-build';
  }
}

export function loadRuntimeConfig(ctx: { worktree?: string; directory?: string } = {}, profile?: SpaceProfile | null) {
  // An installed project hook belongs to its own .codeartsdoer directory,
  // even when CodeArts reports a parent Git worktree.
  const plugin = dirname(fileURLToPath(import.meta.url));
  const installed = ['plugin','agentguard-runtime'].includes(basename(plugin)) && basename(dirname(plugin))==='.codeartsdoer';
  const workspace = installed ? dirname(dirname(plugin)) : resolve(ctx.directory || ctx.worktree || process.cwd());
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
  const root = installed && profile ? workspace : process.env.AGENTGUARD_WORKSPACE_ROOT?.trim() || value('workspaceRoot') || workspace;
  if (!isAbsolute(root)) throw new Error('AgentGuard workspaceRoot 必须是绝对路径');
  const workspaceRoot = realpathSync.native(root);
  const host = hostname();
  const clientOs: 'windows' | 'posix' = process.platform === 'win32' ? 'windows' : 'posix';
  const key = createHash('sha256').update(JSON.stringify([host,
    clientOs === 'windows' ? workspaceRoot.toLowerCase() : workspaceRoot])).digest('hex').slice(0, 20);
  const sessionId = installed && profile ? `codearts-${key}` : process.env.AGENTGUARD_SESSION?.trim() || value('sessionId') || `codearts-${key}`;
  const taskId = profile ? '' : process.env.AGENTGUARD_TASK?.trim() || value('taskId');
  const token = profile?.token ?? (process.env.AGENTGUARD_EXEC_TOKEN || process.env.AGENTGUARD_TOKEN || 'dev-token-change-me');
  const trusted = new URL(profile?.origin || process.env.AGENTGUARD_URL || 'http://127.0.0.1:8080');
  const base = new URL(profile?.origin || process.env.AGENTGUARD_URL || value('hubUrl') || trusted.href);
  if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password
      || base.search || base.hash || base.pathname !== '/' || base.origin !== trusted.origin
      || base.protocol === 'http:' && !['localhost', '127.0.0.1', '[::1]'].includes(base.hostname)) {
    throw new Error('AgentGuard Hub 地址未绑定到可信来源；请使用空间配置或 AGENTGUARD_URL，远程地址必须为 HTTPS');
  }
  const baseUrl = base.href.replace(/\/$/, '');
  const explicitWs = profile ? undefined : process.env.AGENTGUARD_WS;
  const ws = new URL(explicitWs || `${baseUrl}/ws/agent`);
  if (!explicitWs) ws.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsOrigin = new URL(ws.href);
  if (!['ws:', 'wss:'].includes(ws.protocol) || ws.username || ws.password || ws.hash) throw new Error('AgentGuard WS URL 无效');
  wsOrigin.protocol = ws.protocol === 'wss:' ? 'https:' : 'http:';
  if (wsOrigin.origin !== trusted.origin) throw new Error('AgentGuard WS 地址与可信 Hub 不同源');
  ws.searchParams.set('token', token);
  const conversationTitle = (process.env.AGENTGUARD_CONVERSATION_TITLE?.trim() || value('conversationTitle')).slice(0, 160);
  // T16：正文上报开关（显式声明给服务端）。默认 true（保持 CodeArts 一直上报正文的现状）；
  // 关闭后 message_added 只上报摘要，服务端据此把完整性等级降为"仅摘要不可完整重放"。
  const asFlag = (v: unknown): boolean => v === true || v === 'true' || v === '1' || v === 'on' || v === 'yes';
  const envBody = process.env.AGENTGUARD_REPORT_BODY?.trim().toLowerCase();
  const fileBody = typeof file.reportBody === 'boolean'
    ? file.reportBody
    : (typeof file.reportBody === 'string' ? asFlag(file.reportBody) : undefined);
  const reportBody = envBody !== undefined
    ? !['0', 'false', 'off', 'no'].includes(envBody)
    : (fileBody ?? true);
  return { sessionId, taskId, conversationTitle, workspaceRoot, host, clientOs, token, baseUrl, wsUrl: ws.href, reportBody };
}
