import assert from 'node:assert/strict';
import { HubClient } from '../dist/hub_client.js';
import { RestClient } from '../dist/rest_client.js';

process.env.AGENTGUARD_TASK = 'fixture-task';
delete process.env.AGENTGUARD_CODEARTS_PROFILE;
process.env.AGENTGUARD_EXEC_TOKEN = 'fixture-token';
process.env.AGENTGUARD_SESSION = 'fixture-session';
const { AgentGuardPlugin } = await import('../dist/index.js?copy=offline');

HubClient.prototype.connect = () => {};
HubClient.prototype.event = () => {};
// 模拟 Hub 不可达：所有许可请求都返回「离线拒绝」
HubClient.prototype.permit = async () => ({ decision: 'deny', reason: 'Hub 连接已关闭', offline: true });
RestClient.prototype.bindSession = async () => {};
RestClient.prototype.health = async () => true;
RestClient.prototype.listPendingApprovals = async () => ({ items: [] });

const plugin = await AgentGuardPlugin();
const before = 'tool.execute.before';

// 1) 只读安全命令（ls）离线应「放行」→ 不抛错
await plugin[before]({ tool: 'pwsh', sessionID: 's', callID: 'c-ls' }, { args: { command: 'ls -la' } });

// 2) 高危命令（rm -rf）离线应「拒绝」
await assert.rejects(
  plugin[before]({ tool: 'pwsh', sessionID: 's', callID: 'c-rm' }, { args: { command: 'rm -rf ./tmp' } }),
  /离线兜底.*拒绝/,
  'high-risk command must be denied offline',
);

// 3) 可疑命令（mv）离线无审批通道 → 保守拒绝
await assert.rejects(
  plugin[before]({ tool: 'pwsh', sessionID: 's', callID: 'c-mv' }, { args: { command: 'mv a b' } }),
  /保守拒绝/,
  'suspicious command must be conservatively denied offline',
);

// 4) 文件类工具离线仍 fail-closed（不走命令兜底）
await assert.rejects(
  plugin[before]({ tool: 'edit', sessionID: 's', callID: 'c-edit' }, { args: { filePath: 'x.txt', newString: 'y' } }),
  /熔断|离线/,
  'file tool must still fail closed offline',
);

console.log('OFFLINE_FALLBACK_PASS');
