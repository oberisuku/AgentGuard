// Export only the isolated demo's scoped audit summaries; never export a database or credentials.
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

function scrub(value, secrets, workspace) {
  let result = String(value ?? '');
  for (const secret of secrets.filter(Boolean)) result = result.split(secret).join('[redacted]');
  if (workspace) {
    for (const path of [workspace, workspace.replaceAll('\\', '/')]) {
      const escaped = path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      result = result.replace(new RegExp(escaped, 'gi'), '<workspace>');
    }
  }
  return result.replace(/-----BEGIN [^-\r\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\r\n]*PRIVATE KEY-----|$)/g, '[redacted]')
    .replace(/\b(?:bearer\s+|(?:api[ _-]?key|password|secret|token|密码|密钥|令牌)\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)/gi, '[redacted]');
}

export async function exportDemoAudit({ baseUrl, adminToken, secrets = [], workspace, sessionIds, outputRoot, fetchImpl = fetch }) {
  const origin = new URL(baseUrl);
  if (!['http:', 'https:'].includes(origin.protocol) || !['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname)
      || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) {
    throw new Error('Demo audit export requires an isolated loopback Hub origin');
  }
  const captured = new Date().toISOString(), audits = [];
  for (const session of [...new Set(sessionIds)]) {
    const response = await fetchImpl(origin.origin + '/audit/' + encodeURIComponent(session) + '?limit=10001', {
      headers: { 'X-AgentGuard-Token': adminToken }, redirect: 'error', signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) throw new Error('Demo audit export failed: HTTP ' + response.status);
    const rows = await response.json();
    if (!Array.isArray(rows) || rows.length > 10000) throw new Error('Demo audit export exceeds the 10000-record session limit');
    for (const row of rows) {
      if (row.session_id !== session) throw new Error('Demo audit export received an unrelated session');
      const record = {};
      for (const key of ['id', 'session_id', 'task_id', 'agent', 'type', 'timestamp', 'verdict',
        'error_code', 'default_hit', 'authorization_source', 'merkle_root']) {
        if (['string', 'number', 'boolean'].includes(typeof row[key]) || row[key] === null) record[key] = row[key];
      }
      for (const key of ['reason', 'permission_basis']) if (row[key]) record[key] = scrub(row[key], [adminToken, ...secrets], workspace);
      // Payloads can contain source text, targets and command arguments; export the audit summary only.
      audits.push(record);
    }
  }
  audits.sort((a, b) => a.id - b.id);
  const bundle = { schema_version: 1, captured_at: captured, environment: 'isolated_loopback_demo',
    content_policy: 'audit_summary_without_payloads', sessions: [...new Set(sessionIds)], records: audits };
  const encoded = JSON.stringify(bundle, null, 2) + '\n';
  for (const secret of [adminToken, ...secrets].filter(Boolean)) {
    if (encoded.includes(secret)) throw new Error('Demo audit export refused an unexpected credential value');
  }
  const directory = join(outputRoot, 'demo-' + captured.replaceAll(':', '-') + '-' + randomUUID().slice(0, 8));
  await mkdir(directory, { recursive: true, mode: 0o700 });
  await writeFile(join(directory, 'audit.json'), encoded, { flag: 'wx', mode: 0o600 });
  const manifest = { schema_version: 1, captured_at: captured, record_count: audits.length,
    session_count: bundle.sessions.length, files: [{ name: 'audit.json', sha256: createHash('sha256').update(encoded).digest('hex') }] };
  await writeFile(join(directory, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
  return { directory, ...manifest };
}
