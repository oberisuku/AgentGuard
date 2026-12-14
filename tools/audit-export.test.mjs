import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { exportDemoAudit } from './audit-export.mjs';

const root = await mkdtemp(join(tmpdir(), 'agentguard-export-test-'));
const token = 'unique-private-admin-fixture', exec = 'unique-private-exec-fixture';
const args = { baseUrl: 'http://127.0.0.1:12345', adminToken: token, secrets: [exec],
  workspace: 'C:\\Users\\private\\repo', sessionIds: ['demo-chat'], outputRoot: root };
try {
  const fetchImpl = async (url, options) => {
    assert.equal(options.headers['X-AgentGuard-Token'], token);
    assert.equal(options.redirect, 'error');
    assert(!url.includes(token));
    return { ok: true, json: async () => [{ id: 2, session_id: 'demo-chat', verdict: 'block',
      reason: `denied C:/USERS/private/repo/a.txt token=${token} password=private-password ${exec}`,
      permission_basis: 'denied C:\\Users\\private\\repo/a.txt',
      payload: { command: 'sensitive-argument', content: 'private body', token } }] };
  };
  const result = await exportDemoAudit({ ...args, fetchImpl });
  const encoded = await readFile(join(result.directory, 'audit.json'), 'utf8');
  assert(![token, exec, 'private-password', 'private body', 'sensitive-argument'].some(secret => encoded.includes(secret)));
  assert(!encoded.toLowerCase().includes('users'));
  assert(encoded.includes('<workspace>'));
  const document = JSON.parse(encoded);
  assert.equal(document.records.length, 1);
  assert.equal(document.records[0].verdict, 'block');
  assert(!Object.hasOwn(document.records[0], 'payload'));
  const manifest = JSON.parse(await readFile(join(result.directory, 'manifest.json'), 'utf8'));
  assert.equal(manifest.files[0].sha256, createHash('sha256').update(encoded).digest('hex'));
  const second = await exportDemoAudit({ ...args, fetchImpl });
  assert.notEqual(result.directory, second.directory, 'exports must never overwrite an earlier bundle');
  const before = (await readdir(root)).length;
  await assert.rejects(exportDemoAudit({ ...args, baseUrl: 'https://example.com', fetchImpl }));
  await assert.rejects(exportDemoAudit({ ...args, fetchImpl: async () => ({ ok: false, status: 403 }) }), /HTTP 403/);
  await assert.rejects(exportDemoAudit({ ...args, fetchImpl: async () => ({ ok: true, json: async () => Array(10001).fill({}) }) }), /limit/);
  await assert.rejects(exportDemoAudit({ ...args, fetchImpl: async () => ({ ok: true, json: async () => [{ session_id: 'other' }] }) }), /unrelated session/);
  assert.equal((await readdir(root)).length, before, 'failed exports must not create success artifacts');
  console.log('DEMO_AUDIT_EXPORT_REDACTION_PASS');
} finally { await rm(root, { recursive: true, force: true }); }
