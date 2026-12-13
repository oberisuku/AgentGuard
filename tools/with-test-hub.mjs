// Provide a dedicated throwaway Hub for legacy DSH scripts that expect an already-running server.
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { stopChild } from './stop-child.mjs';
const script = process.argv[2];
if (!['e2e_hub', 'consistency_matrix'].includes(script)) throw new Error('Choose e2e_hub or consistency_matrix');
const root = fileURLToPath(new URL('../', import.meta.url));
const directory = await mkdtemp(join(tmpdir(), 'agentguard-dsh-acceptance-'));
const probe = createServer();
await new Promise(resolve => probe.listen(0, '127.0.0.1', resolve));
const { port } = probe.address(); await new Promise(resolve => probe.close(resolve));
const token = randomBytes(32).toString('hex');
const env = { ...process.env, AGENTGUARD_HTTP: `http://127.0.0.1:${port}`, AGENTGUARD_WS: `ws://127.0.0.1:${port}/ws/agent`,
  AGENTGUARD_DB: join(directory, 'hub.sqlite'), AGENTGUARD_TOKEN: token, AGENTGUARD_AUTH_MODE: 'single',
  AGENTGUARD_RULES_DIR: join(root, 'extension/rules'), AGENTGUARD_SEMANTIC_ALERTS: '0', WEB_CONCURRENCY: '1', UVICORN_WORKERS: '1' };
const python = process.env.AGENTGUARD_TEST_PYTHON || join(root, 'server/.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const hub = spawn(python, ['-B', '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port), '--log-level', 'error'],
  { cwd: join(root, 'server'), env, windowsHide: true, stdio: ['ignore', 'ignore', 'ignore'] });
let launchError;
hub.once('error', error => { launchError = error; });
const closed = new Promise(resolve => hub.once('close', resolve));
try {
  let ready = false;
  for (let i = 0; i < 100; i++) {
    if (launchError || hub.exitCode !== null) throw new Error('Isolated Hub failed to start');
    if (await fetch(env.AGENTGUARD_HTTP + '/health').then(r => r.ok).catch(() => false)) { ready = true; break; }
    await delay(100);
  }
  if (!ready) throw new Error('Isolated Hub startup timed out');
  const code = await new Promise(resolve => {
    const child = spawn(process.execPath, [`extension-dsh/test/${script}.mjs`], { cwd: root, env, windowsHide: true, stdio: 'inherit' });
    child.once('error', () => resolve(1)); child.once('close', resolve);
  });
  process.exitCode = code ?? 1;
} finally {
  await stopChild(hub); await closed;
  await rm(directory, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
}
