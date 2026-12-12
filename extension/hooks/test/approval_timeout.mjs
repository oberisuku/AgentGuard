import assert from 'node:assert/strict';
import { createRequire, syncBuiltinESMExports } from 'node:module';

const childProcess = createRequire(import.meta.url)('node:child_process');
const popupTimeouts = [];
childProcess.execFile = (_file, _args, opts) => {
  assert.ok(Number.isInteger(opts.timeout), 'popup timeout must be an integer');
  popupTimeouts.push(opts.timeout);
  return { exitCode: 0, killed: false };
};
syncBuiltinESMExports();

const { HubClient } = await import('../dist/hub_client.js');
const { RestClient } = await import('../dist/rest_client.js');
const { AgentGuardPlugin } = await import('../dist/index.js');

HubClient.prototype.connect = () => {};
HubClient.prototype.lease = async () => ({ granted: true, leaseId: 'fixture-lease' });
HubClient.prototype.holdsLease = () => true;
HubClient.prototype.validateFileLease = async () => {};
HubClient.prototype.releaseLeaseById = () => {};
HubClient.prototype.event = () => {};
let permits = 0;
HubClient.prototype.permit = async () => ++permits === 1
  ? { decision: 'ask', approvalId: '42', expiresAt: (Date.now() + 25000.68) / 1000 }
  : { decision: 'allow' };
RestClient.prototype.bindSession = async () => {};
RestClient.prototype.getApproval = async () => ({ state: 'Approved' });
process.env.AGENTGUARD_TASK = 'fixture-task';
delete process.env.AGENTGUARD_CODEARTS_PROFILE;
process.env.AGENTGUARD_EXEC_TOKEN = 'fixture-token';

const hook = await AgentGuardPlugin();
await hook['tool.execute.before']({ tool: 'edit', sessionID: 'fixture', callID: 'fractional-expiry' },
  { args: { filePath: 'fixture.txt' } });
assert.equal(permits, 2, 'approved file tool replays its permit');
assert.equal(popupTimeouts.length, 0, 'the execution Hook does not launch a system approval popup');
console.log('APPROVAL_TIMEOUT_PASS');
