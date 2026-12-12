import assert from 'node:assert/strict';
import { HubClient } from '../dist/hub_client.js';
import { RestClient } from '../dist/rest_client.js';

// Each import represents a registration of the real plugin in one host process.
process.env.AGENTGUARD_TASK = 'fixture-task';
delete process.env.AGENTGUARD_CODEARTS_PROFILE;
process.env.AGENTGUARD_EXEC_TOKEN = 'fixture-token';
process.env.AGENTGUARD_SESSION = 'fixture-session';
const { AgentGuardPlugin: loadFirst } = await import('../dist/index.js?copy=first');
const { AgentGuardPlugin: loadSecond } = await import('../dist/index.js?copy=second');
HubClient.prototype.connect = () => {};
HubClient.prototype.lease = async () => ({ granted: true, leaseId: 'fixture-lease' });
HubClient.prototype.holdsLease = () => true;
HubClient.prototype.validateFileLease = async () => {};
HubClient.prototype.releaseLeaseById = () => {};
let permits = 0;
let approvals = 0;
const observed = [];
const requested = [];
HubClient.prototype.event = (event) => observed.push(event);
HubClient.prototype.permit = async (request) => {
  requested.push(request);
  permits += 1;
  return permits === 1 ? { decision: 'allow' } : { decision: 'ask', reason: 'read only' };
};
RestClient.prototype.bindSession = async () => {};
RestClient.prototype.createAuthorization = async () => ++approvals;
const first = await loadFirst();
const second = await loadSecond();
const before = 'tool.execute.before';
const after = 'tool.execute.after';
const tool = { tool: 'edit', sessionID: 'host-session', callID: 'host-call-one' };
const original = { args: { filePath: 'approval-sample.txt', newString: 'sample text' } };

await first[before](tool, original);
await second[before](tool, structuredClone(original));
assert.equal(permits, 1, 'One permit for identical successive before hooks');
assert.equal(requested[0].callId, tool.callID, 'The permit carries the host call ID');
assert.equal(observed.some((event) => event.type === 'tool_pre_execute'), false,
  'A regulated file tool is audited by the permit alone');
await assert.rejects(second[before](tool, { args: { ...original.args, newString: 'other text' } }), /参数已变化/);
assert.equal(permits, 1, 'Changed arguments did not inherit the previous verdict');
await first[after](tool, {});
await assert.rejects(first[before]({ ...tool, callID: 'host-call-two' }, original), /申请 #1/);
await assert.rejects(second[before]({ ...tool, callID: 'host-call-two' }, original), /申请 #1/);
assert.equal(permits, 2, 'A distinct tool call gets its own permit');
assert.equal(approvals, 1, 'Duplicate hooks share any approval request from that call');
console.log('TOOL_CALL_ONCE_PASS');
