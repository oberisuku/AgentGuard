// Local isolated demo; never uses a production URL, token or database.
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
const root = fileURLToPath(new URL('../', import.meta.url));
console.log('Starting an isolated loopback demo with actual adapters; build extension/hooks first.');
const child = spawn(process.execPath, ['server/tests/codearts_security_e2e.mjs'], {
  cwd: root, windowsHide: true, stdio: ['inherit', 'inherit', 'inherit', 'ipc'], env: { ...process.env, AGENTGUARD_DEMO_HOLD: '1',
    WEB_CONCURRENCY: '1', UVICORN_WORKERS: '1' },
});
const stop = () => { if (child.connected) child.send({ type: 'stop-demo' }, () => {}); };
process.on('SIGINT', stop);
process.on('SIGTERM', stop);
process.on('message', message => { if (message?.type === 'stop-demo') stop(); });
child.on('error', () => { console.error('Cannot start demo'); process.exitCode = 1; });
child.on('close', code => {
  process.exitCode = code ?? 1;
  if (process.connected) process.disconnect();
});
