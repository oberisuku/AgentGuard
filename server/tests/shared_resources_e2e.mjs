// Isolated space-mode Hub with actual CodeArts and DSH file entry points.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir, hostname } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import { HubClient as DshClient } from '../../extension-dsh/src/hub_client.js';
import { installIntercept } from '../../extension-dsh/src/hooks/intercept.js';
import { stopChild } from '../../tools/stop-child.mjs';

const directory = fileURLToPath(new URL('../', import.meta.url));
const python = process.env.AGENTGUARD_TEST_PYTHON ||
  join(directory, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const root = await mkdtemp(join(tmpdir(), 'agentguard-shared-e2e-'));
const probe = createServer();
await new Promise(resolve => probe.listen(0, '127.0.0.1', resolve));
const { port } = probe.address();
await new Promise(resolve => probe.close(resolve));
const url = 'http://127.0.0.1:' + port;
const bootstrap = randomBytes(32).toString('hex');
const child = spawn(python, ['-B', '-m', 'uvicorn', 'app.spaces:app', '--host', '127.0.0.1', '--port', String(port)],
  { cwd: directory, windowsHide: true, env: { ...process.env, AGENTGUARD_SPACES_DIR: join(root, 'spaces'),
    AGENTGUARD_DB: join(root, 'legacy.sqlite'), AGENTGUARD_BOOTSTRAP_TOKEN: bootstrap,
    AGENTGUARD_SEMANTIC_ALERTS: '0' }, stdio: ['ignore', 'ignore', 'pipe'] });
let stderr = '';
child.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-4000); });
const closed = new Promise(resolve => child.once('close', resolve));
let hooks, dsh;
async function until(check) {
  for (let i = 0; i < 100; i++) {
    const result = await check();
    if (result) return result;
    await delay(100);
  }
  throw new Error('Isolated Hub timed out');
}
async function api(path, token, body, method = 'POST') {
  const response = await fetch(url + path, { method, headers: {
    'X-AgentGuard-Token': token, 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(8000) });
  const value = await response.json();
  assert(response.ok, JSON.stringify(value));
  return value;
}
try {
  await until(() => fetch(url + '/health').then(r => r.ok).catch(() => false));
  const space = await api('/space/bootstrap', bootstrap,
    { name: 'Local test', kind: 'private', manager_name: 'Owner' });
  const web = space.tokens.web, exec = space.tokens.exec;
  Object.assign(process.env, { AGENTGUARD_URL: url, AGENTGUARD_WS: 'ws://127.0.0.1:' + port + '/ws/agent',
    AGENTGUARD_TASK: '', AGENTGUARD_EXEC_TOKEN: exec, AGENTGUARD_WORKSPACE_ROOT: root,
    AGENTGUARD_SESSION: 'resource-chat', AGENTGUARD_DEVICE_FILE: join(root, 'device-key'),
    AGENTGUARD_CONFIG: join(root, 'config.json') });
  delete process.env.AGENTGUARD_CODEARTS_PROFILE;
  await writeFile(process.env.AGENTGUARD_CONFIG, '{}');
  const file = join(root, 'report.txt');
  await writeFile(file, 'v7');
  const { AgentGuardPlugin } = await import('../../extension/hooks/dist/index.js');
  hooks = await AgentGuardPlugin({ worktree: root, directory: root });
  const before = hooks['tool.execute.before'], after = hooks['tool.execute.after'];
  await assert.rejects(before({ tool: 'read', callID: 'first' }, { args: { filePath: file } }), /等待确认/);
  const drafts = await api('/space/workspaces', web, undefined, 'GET');
  await api('/space/workspaces/' + drafts.items[0].id + '/approve', web);
  const task = (await api('/space/workspaces', web, undefined, 'GET')).items[0];
  // Grant writing explicitly, then exercise version conflict independently of approval waits.
  await api('/tasks/workspace-' + task.id + '/permissions', web,
    { path: file, level: 'write', client_os: process.platform === 'win32' ? 'windows' : 'posix' });
  const read = { tool: 'read', callID: 'read-v7' };
  await before(read, { args: { filePath: file } });
  await after(read, {});

  dsh = new DshClient({ hubUrl: 'ws://127.0.0.1:' + port + '/ws/agent',
    token: exec, workspaceRoot: root, clientOs: process.platform === 'win32' ? 'windows' : 'posix' });
  dsh.start();
  await until(() => dsh.connected);
  await api('/space/workspaces/register', exec, { session_id: 'dsh-resource-chat',
    runtime_id: 'dsh-resource-runtime', workspace_root: root,
    client_os: process.platform === 'win32' ? 'windows' : 'posix', host: hostname() });
  const callbacks = new Map();
  const guard = installIntercept({ on(name, fn) {
    callbacks.set(name, fn); return () => callbacks.delete(name);
  } }, dsh, {}, { sessionIdOf: () => 'dsh-resource-chat', runtimeId: 'dsh-resource-runtime' });
  const run = callbacks.get('tools/pre-execute');
  const write = { name: 'write', callId: 'dsh-v8', arguments: { path: file } };
  await run(write, async () => ({ kind: 'allow' }));
  await writeFile(file, 'v8');
  await callbacks.get('tools/result')(write, {});
  await assert.rejects(before({ tool: 'write', callID: 'stale-v7' },
    { args: { filePath: file } }), /VERSION_CONFLICT/);
  const reread = { tool: 'read', callID: 'read-v8' };
  await before(reread, { args: { filePath: file } });
  await after(reread, {});
  const fresh = { tool: 'write', callID: 'fresh-v8' };
  await before(fresh, { args: { filePath: file } });
  await after(fresh, { error: 'synthetic failure' });
  guard.dispose();
  console.log('SPACE_RESOURCE_VERSION_E2E_PASS');
} catch (error) {
  console.error(error, stderr.replace(/token=[^"\s]+/g, 'token=[test-token]'));
  process.exitCode = 1;
} finally {
  dsh?.stop();
  await hooks?.event({ event: { type: 'server.instance.disposed' } });
  await stopChild(child);
  await closed;
  await rm(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  process.exit(process.exitCode || 0);
}
