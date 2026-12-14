// Integration: normal demo stop must retain both redacted snapshots and stop its isolated Hub.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { stopChild } from './stop-child.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const directory = await mkdtemp(join(tmpdir(), 'agentguard-demo-export-check-'));
const child = spawn(process.execPath, ['tools/demo.mjs', '--export-dir', directory], {
  cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe', 'ipc'],
});
let output = '', stopped = false, launchError;
child.stdout.on('data', chunk => {
  output = (output + chunk).slice(-64000);
  if (!stopped && output.includes('DEMO_READY ')) {
    stopped = true;
    child.send({ type: 'stop-demo' }, () => {});
  }
});
child.stderr.on('data', chunk => { output = (output + chunk).slice(-64000); });
child.on('error', error => { launchError = error; });
const timeout = setTimeout(() => { launchError = new Error('Demo export integration timed out'); void stopChild(child); }, 120000);
try {
  const code = await new Promise(resolve => child.once('close', resolve));
  assert(!launchError, launchError?.message);
  assert.equal(code, 0, 'Demo must finish successfully; rerun tools/demo.mjs for diagnostics');
  const exports = [...output.matchAll(/^DEMO_AUDIT_EXPORTED (.+)\r?$/gm)].map(match => match[1].trim());
  assert.equal(exports.length, 2, 'normal stop must export before viewing and again before cleanup');
  assert.notEqual(exports[0], exports[1]);
  const token = output.match(/Temporary demo admin token: (\S+)/)?.[1];
  assert(token);
  for (const path of exports) {
    const encoded = await readFile(join(path, 'audit.json'), 'utf8');
    const audit = JSON.parse(encoded), manifest = JSON.parse(await readFile(join(path, 'manifest.json'), 'utf8'));
    assert.equal(audit.environment, 'isolated_loopback_demo');
    assert.equal(audit.records.length, manifest.record_count);
    assert(manifest.record_count > 0 && manifest.session_count === 4);
    assert(!encoded.includes(token) && !encoded.includes('agentguard-codearts-e2e-'));
    assert(audit.records.every(record => !Object.hasOwn(record, 'payload')));
    assert.equal(manifest.files[0].sha256, createHash('sha256').update(encoded).digest('hex'));
  }
  const url = output.match(/DEMO_READY (http:\/\/127\.0\.0\.1:\d+)\/ui\//)?.[1];
  assert(url);
  await assert.rejects(fetch(url + '/health', { signal: AbortSignal.timeout(2000) }));
  assert(output.includes('CODEARTS_REMINDER_HUB_PASS') && output.includes('CODEARTS_SECURITY_E2E_PASS'));
  console.log('DEMO_EXPORT_STOP_AND_CLEANUP_PASS');
} finally {
  clearTimeout(timeout);
  await stopChild(child);
  await rm(directory, { recursive: true, force: true });
}
