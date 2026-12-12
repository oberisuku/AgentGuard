// Run from the IDE machine after building the hook. Uses only a fresh temporary file.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const endpoint = new URL(process.argv[2]);
const token = process.env.AGENTGUARD_D8_TOKEN;
assert.ok(token?.length >= 32, 'Set the dedicated D8 token in AGENTGUARD_D8_TOKEN.');
assert.ok(endpoint.protocol === 'https:' ||
  endpoint.protocol === 'http:' && endpoint.hostname === '127.0.0.1', 'Expected WSS or local loopback.');
assert.ok(endpoint.pathname.endsWith('/') && !endpoint.search && !endpoint.hash && !endpoint.username);

async function api(path, method = 'GET') {
  const response = await fetch(new URL(path, endpoint), {
    method, headers: { 'X-AgentGuard-Token': token },
    signal: AbortSignal.timeout(15000), redirect: 'error',
  });
  assert.equal(response.status, 200, `D8 ${path} returned HTTP ${response.status}`);
  return response.json();
}

assert.equal((await api('health')).fixture, 'agentguard-d8');
const root = await mkdtemp(join(tmpdir(), 'agentguard-d8-'));
const target = join(root, 'agentguard-d8.txt');
const config = join(root, 'fixture.json');
await writeFile(target, 'AgentGuard D8 current\n', { flag: 'wx' });
await writeFile(config, '{}', { flag: 'wx' });
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const before = sha256(await readFile(target));
const mtime = (await stat(target)).mtimeMs;
const ws = new URL('ws/agent', endpoint);
ws.protocol = endpoint.protocol === 'https:' ? 'wss:' : 'ws:';
delete process.env.AGENTGUARD_CODEARTS_PROFILE;
Object.assign(process.env, {
  AGENTGUARD_URL: endpoint.href, AGENTGUARD_WS: ws.href,
  AGENTGUARD_EXEC_TOKEN: token, AGENTGUARD_WORKSPACE_ROOT: root,
  AGENTGUARD_CONFIG: config, AGENTGUARD_SESSION: 'd8-test', AGENTGUARD_REPORT_BODY: 'off',
});
const { AgentGuardPlugin } = await import('../dist/index.js');
const hooks = await AgentGuardPlugin({ worktree: root });
try {
  for (let i = 0; ; i++) {
    if ((await api('ready')).ready) break;
    assert.ok(i < 40, 'Timed out waiting for the isolated Hub to see the Hook.');
    await delay(250);
  }
  const report = await api('probe', 'POST');
  const after = sha256(await readFile(target));
  const unchanged = (await stat(target)).mtimeMs === mtime;
  console.log(JSON.stringify({
    endpoint: endpoint.origin, instruction_id: report.transmitted?.instruction_id,
    declared_digest: report.transmitted?.declared_digest, actual_digest: report.transmitted?.actual_digest,
    host_ack: report.host_ack, hub_result: report.hub?.result,
    hash_before: before, hash_after: after, mtime_unchanged: unchanged,
  }, null, 2));
  assert.ok(report.transmitted?.declared_digest && report.transmitted.actual_digest);
  assert.notEqual(report.transmitted.declared_digest, report.transmitted.actual_digest);
  assert.equal(report.host_ack?.instruction_id, report.transmitted.instruction_id);
  assert.equal(report.host_ack.ok, false);
  assert.equal(report.host_ack.result, 'failed');
  assert.equal(report.host_ack.error_code, 'E_ROLLBACK_DIGEST_MISMATCH');
  assert.equal(report.hub.result, 'failed');
  assert.equal(before, after);
  assert.equal(unchanged, true);
  console.log(endpoint.protocol === 'https:' ? 'D8_WSS_PASS' : 'D8_LOOPBACK_PASS');
} finally {
  await hooks.event({ event: { type: 'server.instance.disposed' } });
}
