import assert from 'node:assert/strict';

const { HubClient } = await import('../dist/hub_client.js');
const { RestClient } = await import('../dist/rest_client.js');
const { AgentGuardPlugin } = await import('../dist/index.js');

HubClient.prototype.connect = () => {};
HubClient.prototype.event = () => {};
const bindings = [];
RestClient.prototype.bindSession = async (id, task, fields) => bindings.push({ id, task, ...fields });
process.env.AGENTGUARD_TASK = 'title-fixture';
delete process.env.AGENTGUARD_CODEARTS_PROFILE;
process.env.AGENTGUARD_EXEC_TOKEN = 'fixture-token';
process.env.AGENTGUARD_CONVERSATION_TITLE = '旧工作区名';

let finishLookup;
const hook = await AgentGuardPlugin({ client: { session: {
  get: ({ path: { id } }) => id === 'chat-a'
    ? Promise.resolve({ data: { id, title: '来自宿主的既有标题' } })
    : new Promise(resolve => { finishLookup = resolve; }),
} } });

await hook['chat.message']({ sessionID: 'chat-a' }, {});
await new Promise(resolve => setImmediate(resolve));
assert.equal(bindings.at(-1).conversation_title, '来自宿主的既有标题');
const firstId = bindings.at(-1).id;
const runtimeId = bindings.at(-1).runtime_id;

await hook['chat.message']({ sessionID: 'chat-b' }, {});
const secondId = bindings.at(-1).id;
assert.notEqual(secondId, firstId);
assert.equal(bindings.at(-1).conversation_title, undefined);
await hook.event({ event: { type: 'session.updated', properties: { info: { id: 'chat-b', title: '改名后的聊天' } } } });
finishLookup({ data: { id: 'chat-b', title: '过时的旧标题' } });
await new Promise(resolve => setImmediate(resolve));
assert.equal(bindings.at(-1).id, secondId);
assert.equal(bindings.at(-1).runtime_id, runtimeId);
assert.equal(bindings.at(-1).conversation_title, '改名后的聊天');

await hook.event({ event: { type: 'session.updated', properties: { info: { id: 'chat-a', title: '第一个聊天改名' } } } });
assert.equal(bindings.at(-1).id, firstId);
assert.equal(bindings.at(-1).conversation_title, '第一个聊天改名');
assert.equal(bindings.at(-1).runtime_id, runtimeId);
assert.ok(bindings.every(item => item.conversation_title !== '旧工作区名'));
console.log('CONVERSATION_TITLE_PASS');
