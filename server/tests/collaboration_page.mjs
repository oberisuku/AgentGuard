// DOM double for the collaboration page. No browser or real credentials required.
import assert from 'node:assert/strict';
class Node {
  constructor(tag) { this.tag=tag; this.children=[]; }
  append(...nodes) { this.children.push(...nodes); }
  add(n) { this.append(n); }
  replaceChildren(...nodes) { this.children=nodes; }
  get all() { return [this,...this.children.flatMap(c=>c.all)]; }
}
const root=new Node('section');
globalThis.document={getElementById:()=>root,createElement:tag=>new Node(tag)};
globalThis.Option=class extends Node {
  constructor(text,value) { super('option');this.textContent=text;this.value=value; }
};
const {apiClient}=await import('../web/api.js');
const {collaborationPage}=await import('../web/collaboration.js');
const api=collaborationPage(msg=>assert.fail(msg));
const room={
 id:'local',goal:'<script>ignored</script>',sessions:{CodeArts:'one',DSH:'two'},
 intents:{CodeArts:'规划接口'}, requests:{1:{action:'delegate',actor:'CodeArts',target:'DSH',status:'accept',text:'页面'}},
 events:[{id:'1',actor:'DSH',action:'accept',text:'accepted',at:1}],
 versions:{1:{actor:'CodeArts',title:'接口',version:1,current:false,fetched:['DSH']},
   3:{actor:'DSH',title:'页面',version:1,current:true,inputs:['1'],blocked_by:['1'],fetched:[]},
   2:{actor:'CodeArts',title:'接口',version:2,current:true,kind:'api',stage:'defined',
   fetched:['DSH'],changes:['returns 删除 session_id']}},
 uses:{u:{actor:'DSH',latest:'2',stale:true}}
};
apiClient.get=async()=>({ok:true,data:{rooms:[room]}});
apiClient.post=async path=>{
  assert.equal(path,'/collaboration/local/mode/lead');
  room.lead='CodeArts';
  return {ok:true};
};
function find(text,tag) {
  const n=root.all.find(x=>x.textContent===text&&(!tag||tag===x.tag));
  assert.ok(n,text);
  return n;
}
try {
  await api.open(true);
  find(room.goal,'h2');
  find('DSH 需要复核 接口 v2');
  await find('CodeArts 主导','button').onclick();
  find('CodeArts · 主导');
  find('协作消息').onclick();
  find('accepted');
  find('任务总览').onclick();
  find('接口 v1','button');
  find('页面 v1 · DSH · 待复核').onclick();
  find('引用 接口 v1');
  find('returns 删除 session_id');
} finally { api.reset(); }
assert.equal(root.children.length,0);
console.log('COLLABORATION_PAGE_PASS');
