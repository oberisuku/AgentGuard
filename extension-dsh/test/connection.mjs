import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
import {HubClient} from '../src/hub_client.js';
const sockets=[];
class Wire extends EventTarget {
  readyState=1;
  sent=[];
  constructor(){super();sockets.push(this)}
  send(data){this.sent.push(JSON.parse(data))}
  close(){}
  emit(type,fields={}){this.dispatchEvent(Object.assign(new Event(type),fields))}
  message(data){this.emit('message',{data:JSON.stringify(data)})}
  hello(){this.emit('open');this.message({type:'hello_ack',policy:'fail-closed'})}
}
globalThis.WebSocket=Wire;
const hub=new HubClient({hubUrl:'ws://localhost',reconnectMinMs:2,reconnectMaxMs:5,log:()=>{}});
const req={sessionId:'one',path:'README.md',mode:'read',perCall:true,timeoutMs:900};
hub.start();
const first=sockets[0];
const pending=[hub.requestLease(req),hub.requestLease({...req,sessionId:'two'})];
assert.equal(first.sent.length,0);
first.hello();
await delay(1);
const requests=first.sent.filter(x=>x.type==='lease_request');
assert.equal(requests.length,2);
for(const x of requests.reverse())first.message({type:'lease_result',request_id:x.request_id,granted:true,per_call:true,lease_id:x.session_id});
assert.deepEqual((await Promise.all(pending)).map(x=>x.leaseId),['one','two']);
const inflight=hub.requestLease(req);
first.emit('close',{code:1006});
await assert.rejects(inflight);
const waiting=hub.waitForReady(null,500);
await delay(30);
const second=sockets.at(-1);
assert.notEqual(second,first);
second.hello();
await waiting;
first.emit('close',{code:1006});
assert.equal(hub.connected,true);
assert.equal(second.sent.filter(x=>x.type==='lease_request').length,0);
second.emit('close',{code:1006});
const ctrl=new AbortController();
const canceled=hub.requestPermit({...req,signal:ctrl.signal});
ctrl.abort();
await assert.rejects(canceled,{code:'ABORTED'});
await assert.rejects(hub.requestLease({...req,timeoutMs:20}),{code:'HUB_OFFLINE'});
const last=hub.requestLease(req);
sockets.at(-1).emit('close',{code:4401});
await assert.rejects(last,{code:'HUB_OFFLINE'});
hub.stop();
hub.start();
const stopped=hub.requestLease(req);
hub.stop();
await assert.rejects(stopped,{code:'HUB_OFFLINE'});
assert.equal(hub._listeners.ready.size,0);
console.log('DSH_CONNECTION_PASS');
