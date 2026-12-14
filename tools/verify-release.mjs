// Reproducible engineering checks. A green run does not attest an IDE/ECS or physical shared-drive session.
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const args = process.argv.slice(2);
if (args.some(arg => !['--full', '--help', '--repeat'].includes(arg))) throw new Error('Use --full, --repeat or --help');
if (args.includes('--help')) {
  console.log('node tools/verify-release.mjs [--full] [--repeat]\n--full: include all server tests; --repeat: run real local adapter workflows twice');
  process.exit(0);
}
const directory = join(root, 'server/data/acceptance', new Date().toISOString().replaceAll(':', '-') + '-' + randomUUID().slice(0, 8));
await mkdir(directory, { recursive: true });
const env = { ...process.env, PYTHONDONTWRITEBYTECODE: '1', WEB_CONCURRENCY: '1', UVICORN_WORKERS: '1',
  AGENTGUARD_DB: join(directory, 'legacy.sqlite'), AGENTGUARD_SPACES_DIR: join(directory, 'spaces'),
  AGENTGUARD_AUTH_MODE: 'single', AGENTGUARD_TOKEN: 'acceptance-fixture-token',
  AGENTGUARD_MAAS_ENDPOINT: '', AGENTGUARD_MAAS_MODEL: '', AGENTGUARD_MAAS_API_KEY: '',
  AGENTGUARD_VERIFIER_ENDPOINT: '', AGENTGUARD_VERIFIER_MODEL: '', AGENTGUARD_VERIFIER_API_KEY: '' };
delete env.AGENTGUARD_DEMO_HOLD;
const python = env.AGENTGUARD_TEST_PYTHON || join(root, 'server/.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const results = [];
const manifest = { created_at: new Date().toISOString(), environment: 'local_loopback_and_test_doubles',
  full_server_suite: args.includes('--full'), engineering_passed: false, delivery_ready: false,
  manual_acceptance: ['M01', 'M02', 'M03', 'M08', 'T22-1', 'T24-1'].map(task => ({ task, status: 'pending_current_build' })),
  external_dependency: [{ task: 'T22-2', status: 'host_checkpoint_read_interface_required' }], results };
function execute(command, argv, cwd = root) {
  return new Promise(resolveResult => {
    const child = spawn(command, argv, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let output = '', error;
    child.stdout.on('data', bytes => { output = (output + bytes).slice(-32000); });
    child.stderr.on('data', bytes => { output = (output + bytes).slice(-32000); });
    child.on('error', value => { error = value.code || 'spawn failed'; });
    const timer = setTimeout(() => { error = 'timed out'; child.kill(); }, 20 * 60 * 1000);
    const stop = () => { child.kill(); };
    process.once('SIGINT', stop); process.once('SIGTERM', stop);
    child.once('close', code => {
      clearTimeout(timer); process.removeListener('SIGINT', stop); process.removeListener('SIGTERM', stop);
      resolveResult({ code, output, error });
    });
  });
}
async function check(name, command, argv, cwd) {
  console.log('Checking ' + name);
  const start = Date.now(), result = await execute(command, argv, cwd);
  const markers = [...new Set(result.output.match(/[A-Z][A-Z0-9_]*(?:PASS|PASSED)/g) || [])];
  const row = { name, exit_code: result.code, seconds: (Date.now() - start) / 1000, markers };
  if (result.error) row.error = result.error;
  const pytest = result.output.match(/\d+ passed[^\r\n]*/g);
  if (pytest) row.pytest_summary = pytest.at(-1);
  results.push(row);
  if (result.code !== 0 || result.error) throw new Error(name + ' failed; rerun its documented command for details');
}
try {
  const commit = await execute('git', ['rev-parse', 'HEAD']);
  manifest.commit = commit.output.trim();
  if (commit.code !== 0) throw new Error('Cannot fingerprint source tree');
  const tracked = await new Promise((resolveList, reject) => {
    const child = spawn('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard', '--',
      'server/app', 'server/tests', 'server/web', 'server/pyproject.toml', 'extension', 'extension-dsh', 'tools'],
      { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
    const chunks = []; child.stdout.on('data', chunk => chunks.push(chunk)); child.once('error', reject);
    child.once('close', code => code === 0 ? resolveList(Buffer.concat(chunks).toString('utf8').split('\0').filter(Boolean)) : reject(new Error('git source list failed')));
  });
  const digest = createHash('sha256');
  for (const path of [...new Set(tracked)].sort()) digest.update(path + '\0').update(await readFile(join(root, path))).update('\0');
  manifest.source_tree_sha256 = digest.digest('hex');
  await check('Hook TypeScript build', process.execPath, ['extension/hooks/node_modules/typescript/bin/tsc', '--noEmitOnError', '-p', 'extension/hooks/tsconfig.json']);
  await check('Hook build identity', process.execPath, ['extension/hooks/scripts/build-info.mjs']);
  manifest.hook = JSON.parse(await readFile(join(root, 'extension/hooks/dist/build-info.json'), 'utf8'));
  const hooks = ['approval_timeout', 'command_tristate', 'conversation_title', 'message_dedup', 'offline_fallback',
    'path_matrix', 'resource_identity', 'runtime_config', 'security_hardening', 'shell_wrap', 'space_switch', 'tool_call_once'];
  for (const name of hooks) await check('Hook ' + name, process.execPath, [`extension/hooks/test/${name}.mjs`]);
  await check('IDE sidebar', process.execPath, ['extension/ide/test.cjs']);
  await check('IDE reminder policies', process.execPath, ['extension/ide/reminders.test.cjs']);
  await check('Audit export redaction', process.execPath, ['tools/audit-export.test.mjs']);
  await check('Demo audit export', process.execPath, ['tools/demo.mjs', '--export-only']);
  await check('Demo export on stop and cleanup', process.execPath, ['tools/demo-export.test.mjs']);
  await check('Web planning workflow', process.execPath, ['server/tests/planning_page.mjs']);
  for (const name of ['approval_flow', 'security_hardening', 'launch_config'])
    await check('DSH ' + name, process.execPath, [`extension-dsh/test/${name}.mjs`]);
  await check('DSH consistency matrix', process.execPath, ['tools/with-test-hub.mjs', 'consistency_matrix']);
  const repeat = args.includes('--repeat') ? 2 : 1;
  for (let i = 1; i <= repeat; i++) {
    await check('DSH adapter lifecycle ' + i, process.execPath, ['tools/with-test-hub.mjs', 'e2e_hub']);
    await check('Actual CodeArts/DSH adapters ' + i, process.execPath, ['server/tests/codearts_security_e2e.mjs']);
    await check('Space resource versions ' + i, process.execPath, ['server/tests/shared_resources_e2e.mjs']);
  }
  delete env.AGENTGUARD_ACCEPTANCE_URL;
  delete env.AGENTGUARD_ACCEPTANCE_BOOTSTRAP_TOKEN;
  await check('Organization API boundaries', process.execPath, ['tools/space-acceptance.mjs']);
  const suite = args.includes('--full') ? ['tests'] : ['tests/test_mcp_approvals.py', 'tests/test_deployment.py', 'tests/test_t22_new_files.py', 'tests/test_command_notifications.py'];
  await check('Server pytest', python, ['-B', '-m', 'pytest', ...suite, '-q', '--tb=short', '-p', 'no:cacheprovider',
    '--basetemp', join(directory, 'pytest')], join(root, 'server'));
  manifest.engineering_passed = true;
} catch (error) { manifest.error = error.message; process.exitCode = 1; }
finally {
  manifest.finished_at = new Date().toISOString();
  await writeFile(join(directory, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  console.log('Evidence: ' + relative(root, join(directory, 'manifest.json')));
  console.log(manifest.engineering_passed ? 'ENGINEERING_CHECKS_PASS; real-host acceptance remains pending' : manifest.error);
}
