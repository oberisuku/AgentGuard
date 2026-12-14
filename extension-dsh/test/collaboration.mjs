import assert from 'node:assert/strict';
import {resolveOperation} from '../src/hooks/observability.js';
for (const name of ['project_overview','mcp__agentguard_collab__project_overview']) {
  assert.equal(resolveOperation(name),null);
}
assert.equal(resolveOperation('view'),'read');
assert.equal(resolveOperation('mcp__files__preview'),'read');
import {collaborationNotifier,watchCollaboration} from '../src/collaboration.js';
const notices=[];
const a={inject:m=>notices.push(m)};
let marker='untrusted';
const alerts=[];
const send=collaborationNotifier({collaborationMarker:async()=>marker},'runtime',message=>alerts.push(message));
const now=Date.now;
let t=0;
Date.now=()=>t;
try {
  await Promise.all([send(a,'s'),send(a,'s')]);
  t+=5000;
  await send(a,'s');
  assert.equal(notices.length,1);
  assert.ok(!JSON.stringify(notices).includes(marker));
  t+=5000;
  marker='next';
  await send(a,'s');
  assert.equal(notices.length,2);
  let tick;
  const stop=watchCollaboration(send,()=>[a],()=> 's',fn=>{tick=fn;return 0;});
  t+=11000;
  marker='idle';
  tick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(notices.length,3);
  stop();
  assert.equal(alerts.length,3);
  assert.ok(alerts.every(message=>message.includes('CodeArts')&&!message.includes('untrusted')));
  t+=11000;
  marker='after-stop';
  tick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(notices.length,3);
} finally { Date.now=now; }
console.log('DSH_COLLABORATION_NOTICE_PASS');
