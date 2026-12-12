import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { WebSocketServer } from 'ws';

const root = await mkdtemp(join(tmpdir(), 'agentguard-profile-'));
const profilePath = join(root, 'space.json');
const events = [], registrations = [], permits = [];
const server = createServer(async (request, response) => {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  if (request.url === '/space/workspaces/register') {
    registrations.push([request.headers['x-agentguard-token'], JSON.parse(Buffer.concat(chunks))]);
  }
  response.setHeader('content-type', 'application/json');
  response.end(JSON.stringify({ state: 'ready', task_id: 'approved-workspace' }));
});
const sockets = new WebSocketServer({ server });
sockets.on('connection', (socket, request) => {
  const token = new URL(request.url, 'http://localhost').searchParams.get('token');
  socket.on('message', buffer => {
    const message = JSON.parse(buffer);
    if (message.type === 'hello') socket.send(JSON.stringify({
      type: 'hello_ack', ok: true, report_body_allowed: token === 'personal',
    }));
    if (message.type === 'permit_request') {
      permits.push([token, message]);
      socket.send(JSON.stringify({ type: 'permit_response', request_id: message.request_id, decision: 'allow' }));
    }
    if (message.type === 'lease_request') socket.send(JSON.stringify({
      type: 'lease_result', request_id: message.request_id, per_call: true,
      granted: true, lease_id: 'fixture-' + message.request_id,
    }));
    if (message.type === 'event') events.push([token, message.event]);
    if (message.type === 'lease_validate') socket.send(JSON.stringify({
      type: 'lease_validation', request_id: message.request_id, granted: true,
    }));
    if (message.type === 'lease_release') socket.send(JSON.stringify({
      type: 'lease_release_ack', request_id: message.request_id, released: true,
    }));
  });
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
process.env.AGENTGUARD_CODEARTS_PROFILE = profilePath;
const origin = 'http://127.0.0.1:' + server.address().port;
const setProfile = (token, id) => writeFile(profilePath, JSON.stringify({
  origin, token, spaceId: id.repeat(32), memberId: id.repeat(32),
}));
const until = async predicate => {
  for (let n = 0; n < 40; n++) {
    if (predicate()) return;
    await delay(50);
  }
  assert.fail('Expected observed protocol event');
};
let hooks;
try {
  await setProfile('personal', '1');
  const { AgentGuardPlugin } = await import('../dist/index.js');
  hooks = await AgentGuardPlugin({ worktree: root });
  const created = (id, title) => hooks.event({
    event: { type: 'session.created', properties: { info: { id, title } } },
  });
  await created('chat-private', 'Private');
  await hooks['tool.execute.before']({ sessionID: 'chat-private', callID: 'private-call', tool: 'read' },
    { args: { filePath: join(root, 'sample.txt') } });
  const chat = (sessionID, content) => hooks['chat.message']({ sessionID },
    { message: { id: 'message-' + sessionID, sessionID, role: 'user', content, timestamp: 1 } });
  await chat('chat-private', 'private-only-message');
  await until(() => events.some(([token, event]) =>
    token === 'personal' && event.payload?.message?.content === 'private-only-message'));

  await setProfile('organization', '2');
  await assert.rejects(
    hooks['tool.execute.before']({ sessionID: 'chat-private', callID: 'blocked', tool: 'read' }, {}),
    /打开新会话/,
  );
  await chat('chat-private', 'must-stay-private');
  await created('chat-group', 'Group');
  await hooks['tool.execute.before']({ sessionID: 'chat-group', callID: 'group-call', tool: 'read' },
    { args: { filePath: join(root, 'sample.txt') } });
  await chat('chat-group', 'group-body-disabled');
  await until(() => events.some(([token, event]) => token === 'organization' && event.type === 'message_added'));
  assert.deepEqual([...new Set(registrations.map(([token, entry]) => token + ':' + entry.conversation_title))],
    ['personal:Private', 'organization:Group']);
  assert.deepEqual(permits.map(([token, entry]) => [token, entry.call_id]), [
    ['personal', 'private-call'], ['organization', 'group-call'],
  ]);
  const groupEvents = events.filter(([token]) => token === 'organization');
  assert(!JSON.stringify(groupEvents).includes('must-stay-private'));
  assert(!JSON.stringify(groupEvents).includes('group-body-disabled'));
  console.log('CODEARTS_SPACE_SWITCH_PASS');
} finally {
  await hooks?.event({ event: { type: 'server.instance.disposed' } });
  for (const socket of sockets.clients) socket.terminate();
  sockets.close();
  await new Promise(resolve => server.close(resolve));
  await rm(root, { recursive: true, force: true });
}
