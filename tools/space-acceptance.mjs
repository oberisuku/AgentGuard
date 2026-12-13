// T24-1 API exercise: isolated local server by default; external runs require explicit test-data consent.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomBytes, randomUUID } from 'node:crypto';
import { mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { stopChild } from './stop-child.mjs';

const repo = fileURLToPath(new URL('../', import.meta.url));
let base = process.env.AGENTGUARD_ACCEPTANCE_URL, bootstrap, directory, server, closed, socket;
const external = Boolean(base), run = 'acceptance-' + randomUUID();
if (external) {
  if (!process.argv.includes('--create-test-space')) throw new Error('External runs create persistent test spaces; pass --create-test-space explicitly');
  const url = new URL(base);
  if (url.username || url.password || url.pathname !== '/' || url.search || url.hash
      || (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname))))
    throw new Error('Use a credential-free HTTPS Hub origin');
  base = url.origin;
  bootstrap = process.env.AGENTGUARD_ACCEPTANCE_BOOTSTRAP_TOKEN;
  if (!bootstrap || bootstrap.length < 32) throw new Error('Bootstrap credential required in AGENTGUARD_ACCEPTANCE_BOOTSTRAP_TOKEN');
} else {
  directory = await mkdtemp(join(tmpdir(), 'agentguard-organization-'));
  const probe = createServer();
  await new Promise(resolve => probe.listen(0, '127.0.0.1', resolve));
  const { port } = probe.address(); await new Promise(resolve => probe.close(resolve));
  base = `http://127.0.0.1:${port}`;
  bootstrap = randomBytes(32).toString('hex');
  const python = process.env.AGENTGUARD_TEST_PYTHON || join(repo, 'server/.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  server = spawn(python, ['-B', '-m', 'uvicorn', 'app.spaces:app', '--host', '127.0.0.1', '--port', String(port), '--log-level', 'error'], {
    cwd: join(repo, 'server'), windowsHide: true, stdio: ['ignore', 'ignore', 'ignore'],
    env: { ...process.env, AGENTGUARD_SPACES_DIR: join(directory, 'spaces'), AGENTGUARD_DB: join(directory, 'legacy.sqlite'),
      AGENTGUARD_BOOTSTRAP_TOKEN: bootstrap, AGENTGUARD_SEMANTIC_ALERTS: '0', WEB_CONCURRENCY: '1', UVICORN_WORKERS: '1' },
  });
  let launchError;
  server.on('error', error => { launchError = error; });
  closed = new Promise(resolve => server.once('close', resolve));
  for (let attempt = 0; attempt < 100; attempt++) {
    if (launchError || server.exitCode !== null) throw new Error('Isolated Hub failed to start');
    if (await fetch(base + '/health', { signal: AbortSignal.timeout(1000) }).then(r => r.ok).catch(() => false)) break;
    await delay(100);
  }
}
async function api(path, token, body, { status = 200, method, member } = {}) {
  const response = await fetch(base + path, { method: method || (body === undefined ? 'GET' : 'POST'),
    redirect: 'error', signal: AbortSignal.timeout(10000), headers: { 'X-AgentGuard-Token': token,
      'Content-Type': 'application/json', ...(member ? { 'X-AgentGuard-Member': member } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body) });
  assert.equal(response.status, status, `${path}: unexpected HTTP ${response.status}`);
  return response.json();
}
try {
  const organization = await api('/space/bootstrap', bootstrap, { name: run, kind: 'organization', manager_name: 'Owner' }, { status: 201 });
  console.log('Created test organization ' + organization.space_id);
  const owner = organization.tokens.web;
  const a = await api('/space/members', owner, { name: 'Member-A' }, { status: 201 });
  const b = await api('/space/members', owner, { name: 'Member-B' }, { status: 201 });
  const other = await api('/space/bootstrap', bootstrap, { name: run + '-other', kind: 'private', manager_name: 'Other' }, { status: 201 });
  await api('/space', b.tokens.web, undefined, { member: a.member_id, status: 403 });
  await api('/space', other.tokens.web, undefined, { member: a.member_id, status: 403 });
  const identity = await api('/space', owner, undefined, { member: a.member_id });
  assert.equal(identity.data_member_id, a.member_id);
  const sid = run + '-chat', runtime = run + '-runtime', path = '/acceptance/' + run;
  const registration = { session_id: sid, workspace_root: path, client_os: 'posix', runtime_id: runtime };
  const draft = await api('/space/workspaces/register', a.tokens.exec, registration);
  assert.equal(draft.state, 'pending');
  await api(`/space/workspaces/${draft.workspace_id}/approve`, a.tokens.web, {});
  assert.equal((await api('/space/workspaces/register', a.tokens.exec, registration)).state, 'ready');
  assert.equal((await api('/space/workspaces', b.tokens.web)).items.length, 0);
  const delegated = await api('/space/workspaces', owner, undefined, { member: a.member_id });
  assert.equal(delegated.items[0].id, draft.workspace_id);
  await api('/space/policy', owner, { manager_approval: true, manager_rollback: true, report_body: false }, { method: 'PUT' });

  const endpoint = base.replace(/^http/, 'ws') + '/ws/agent';
  socket = new WebSocket(endpoint + '?token=' + encodeURIComponent(a.tokens.exec));
  const queue = [], waiting = [];
  socket.addEventListener('message', message => {
    const value = JSON.parse(message.data); if (waiting.length) waiting.shift()(value); else queue.push(value);
  });
  const next = () => new Promise((resolve, reject) => {
    if (queue.length) { resolve(queue.shift()); return; }
    const timer = setTimeout(() => reject(new Error('WebSocket response timed out')), 10000);
    waiting.push(value => { clearTimeout(timer); resolve(value); });
  });
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
  socket.send(JSON.stringify({ type: 'hello', agent: 'codearts', client_os: 'posix', workspace_root: path }));
  assert.equal((await next()).type, 'hello_ack');
  socket.send(JSON.stringify({ type: 'lease_request', request_id: 'lease', session_id: sid, path: path + '/sample.txt',
    mode: 'write', per_call: true, resource: { device_key: randomBytes(32).toString('hex'), resolved_path: path + '/sample.txt', mount: null } }));
  const lease = await next(); assert.equal(lease.granted, true);
  socket.send(JSON.stringify({ type: 'permit_request', request_id: 'write', session_id: sid, runtime_id: runtime,
    tool: 'write', operation: 'write', operation_id: run + '-write', path: path + '/sample.txt', lease_id: lease.lease_id }));
  const pending = await next(); assert.equal(pending.decision, 'ask');
  const approval = '/approvals/' + pending.approval_id;
  await api(approval, b.tokens.web, undefined, { status: 404 });
  await api(approval + '/decide', a.tokens.web, { action: 'approve' }, { status: 403 });
  await api(`/sessions/${sid}/rollback`, a.tokens.web, {}, { status: 403 });
  await api(approval + '/decide', owner, { action: 'approve' }, { member: a.member_id });
  await api(approval + '/decide', owner, { action: 'approve' }, { member: a.member_id, status: 409 });
  const people = (await api('/space/members', owner)).items;
  const credential = people.find(row => row.id === a.member_id).credentials.find(row => row.kind === 'exec');
  const revoked = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Revoked connection did not close')), 10000);
    socket.addEventListener('close', event => { clearTimeout(timer); resolve(event.code); }, { once: true });
  });
  await api('/space/credentials/' + credential.credential_id, owner, undefined, { method: 'DELETE' });
  assert.equal(await revoked, 4401);
  await api('/space', a.tokens.exec, undefined, { status: 401 });
  console.log(external ? 'PRODUCTION_ORGANIZATION_API_PASS' : 'LOCAL_ORGANIZATION_API_PASS');
  console.log('Scope: API identities, member isolation, delegated approval policy and revocation; no IDE or shared-storage execution attested.');
} finally {
  socket?.close();
  if (server) { await stopChild(server); await closed; }
  if (directory) await rm(directory, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
}
