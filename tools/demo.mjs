// Local isolated demo; never uses a production URL, token or database.
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
const root = fileURLToPath(new URL('../', import.meta.url));
const args = process.argv.slice(2);
let exportOnly = false, outputRoot = resolve(root, 'server/data/demo-exports');
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--export-only') exportOnly = true;
  else if (args[i] === '--export-dir' && args[i + 1] && !args[i + 1].startsWith('--')) outputRoot = resolve(args[++i]);
  else throw new Error('Use --export-only and/or --export-dir <directory>');
}
console.log('Starting an isolated loopback demo with actual adapters; build extension/hooks first.');
const child = spawn(process.execPath, ['server/tests/codearts_security_e2e.mjs'], {
  cwd: root, windowsHide: true, stdio: ['inherit', 'inherit', 'inherit', 'ipc'], env: { ...process.env, AGENTGUARD_DEMO_HOLD: '1',
    AGENTGUARD_DEMO_EXPORT_DIR: outputRoot, AGENTGUARD_DEMO_EXPORT_ONLY: exportOnly ? '1' : '0',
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
