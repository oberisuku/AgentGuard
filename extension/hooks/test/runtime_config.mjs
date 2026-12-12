import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { loadRuntimeConfig } from '../dist/runtime_config.js';
import { isCommandTool, resolveOperation } from '../dist/path_args.js';
import { HubClient } from '../dist/hub_client.js';

const root = mkdtempSync(join(tmpdir(), 'agentguard-hook-'));
const moduleUrl = new URL('../dist/runtime_config.js', import.meta.url).href;
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('AGENTGUARD_')));
const inNewProcess = (overrides = {}) => JSON.parse(execFileSync(process.execPath, ['--input-type=module', '-e',
  `import {loadRuntimeConfig} from ${JSON.stringify(moduleUrl)}; const c = loadRuntimeConfig(); console.log(JSON.stringify({sessionId:c.sessionId,taskId:c.taskId}));`],
{ cwd: root, env: { ...env, ...overrides }, encoding: 'utf8' }));

try {
  const first = inNewProcess();
  assert.match(first.sessionId, /^codearts-[0-9a-f]{20}$/);
  assert.deepEqual(inNewProcess(), first);
  writeFileSync(join(root, '.agentguard.json'), JSON.stringify({ sessionId: 'demo-codearts', taskId: 'demo-task' }));
  assert.deepEqual(inNewProcess(), { sessionId: 'demo-codearts', taskId: 'demo-task' });
  assert.equal(inNewProcess({ AGENTGUARD_SESSION: 'operator-choice' }).sessionId, 'operator-choice');
  writeFileSync(join(root, '.agentguard.json'), JSON.stringify({ hubUrl: 'https://untrusted.invalid' }));
  assert.throws(() => inNewProcess(), /Hub/);
  assert.doesNotThrow(() => inNewProcess({ AGENTGUARD_URL: 'https://confirmed.invalid' }));
  assert.throws(() => inNewProcess({ AGENTGUARD_URL: 'http://remote.invalid' }), /HTTPS/);
  assert.throws(() => inNewProcess({ AGENTGUARD_URL: 'https://confirmed.invalid', AGENTGUARD_WS: 'wss://untrusted.invalid/ws/agent' }), /WS/);
  unlinkSync(join(root, '.agentguard.json'));
  assert.equal(loadRuntimeConfig({ worktree: root }).clientOs, process.platform === 'win32' ? 'windows' : 'posix');
  assert.equal(resolveOperation('read_file'), 'read');
  assert.equal(resolveOperation('edit_file'), 'write');
  assert.ok(isCommandTool('zsh') && isCommandTool('powershell'));
  const sent = [];
  const client = new HubClient({ url: 'ws://127.0.0.1:8080/ws/agent', agent: 'codearts',
    sessionId: 'demo-codearts', context: { client_os: 'windows', workspace_root: 'I:\\ict26', host: 'fixture' } });
  // A local transport double controls the handshake without opening a socket.
  client.ws = { readyState: 1, send: frame => sent.push(JSON.parse(frame)) };
  const permit = client.permit({ tool: 'edit_file', path: 'note.txt', operation: 'write', timeoutMs: 1000 });
  assert.equal(sent.length, 0);
  client.onMessage(JSON.stringify({ type: 'hello_ack', ok: true }));
  await Promise.resolve();
  assert.equal(sent[0].operation, 'write');
  assert.equal(sent[0].session_id, 'demo-codearts');
  assert.equal(sent[0].client_os, 'windows');
  client.onMessage(JSON.stringify({ type: 'permit_response', request_id: sent[0].request_id, decision: 'allow' }));
  assert.equal((await permit).decision, 'allow');
  console.log('RUNTIME_CONFIG_PASS');
} finally {
  try { unlinkSync(join(root, '.agentguard.json')); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  rmdirSync(root);
}
