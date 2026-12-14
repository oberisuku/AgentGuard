const examples = [
 ['协同开发',[
 ['CodeArts','发出前端请求','收到前端请求'],
 ['DSH','请求字段说明','收到接口问题'],
 ['CodeArts','交付接口 v1','将登录接口定义交给 DSH。'],
 ['DSH','采用接口 v1','完成前端对接，记录页面对接口的依赖。'],
 ['CodeArts','接口升级至 v2','新增昵称字段，登录页面需要复核。'],
 ['DSH','更新登录页面','适配昵称字段，重新交付并解除待复核状态。'],
 ['CodeArts','验收通过','前端显示「欢迎回来，小明」。']]],
 ['操作审批',[
 ['DSH','请求修改 app.js','只读工作区需要用户批准。'],
 ['用户','核对修改范围','仅允许本轮编辑指定文件。'],
 ['DSH','收到执行回执','已更新登录页面的欢迎语。'],
 ['用户','查看恢复记录','核对文件差异，并确认恢复到修改前版本。']]],
 ['可信核验',[
 ['CodeArts','生成销售报告','销售额 1200 元，退款 200 元，净额 1000 元。'],
 ['用户','修订退款数据','退款变为 260 元，销售额不变。'],
 ['AgentGuard','发现结论过期','独立复算结果为 940 元，原报告多计 60 元。'],
 ['CodeArts','提交修订版','保留销售额依据，更新净额并提交复验。']]]
];
function node(tag,text='',cls=''){
 const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;
}
function button(label,fn){
 const n=node('button',label,'secondary');n.type='button';n.onclick=fn;return n;
}
export function playback(root,events,live=false,compact=false,sample=false){
 let index=live?events.length-1:0, timer, delay=4500;
 const board=node('div','','ag-play'), lane=node('div','','ag-lane'), title=node('strong'), subtitle=node('p'), status=node('small');
 const left=node('b','CodeArts'), right=node('b','DSH'), hub=node('b','AgentGuard');
 lane.append(left,hub,right);
 const controls=node('div','','ag-controls');
 const play=button('播放',()=>timer?pause():start());
 function pause(){if(timer)lane.getAnimations?.({subtree:true}).forEach(a=>a.pause());clearInterval(timer);timer=null;play.textContent='播放';}
 function draw(){
  const [actor,verb,detail]=events[index];
  title.textContent=actor+' · '+verb;subtitle.textContent=detail;
  status.textContent=(live&&!sample?'真实协作记录':'模拟体验')+'　'+(index+1)+' / '+events.length;
  lane.className='ag-lane '+(actor==='DSH'?'reverse':actor==='CodeArts'?'forward':'system');
  lane.hidden=!live&&events===examples[2][1];
  lane.replaceChildren(left,hub,right);
  const collab=live||events===examples[0][1];
  title.hidden=subtitle.hidden=collab;
  if(collab){
   lane.hidden=false;lane.className='transfer';
   const back=actor==='DSH', from=back?3:actor==='CodeArts'?1:2;
   const tasks=node('div');tasks.style.gridColumn=String(from);tasks.style.gridRow='2';
   const tasksDemo=[['完成协作规范','完成后端接口'],['接受前端委托','核对接口字段'],['补充 JSON 说明'],['获取并复核接口'],['新增昵称字段'],['完成昵称适配','通过前端测试'],['完成联调验收']];
   const send=['发出前端请求','请求字段说明','交付接口 v1','确认采用 v1','发布接口 v2','回传登录页面','记录验收结果'];
   const end=['收到前端请求','收到接口问题','收到接口 v1','收到采用反馈','需要复核 v2','收到前端成果','验收通过'];
   for(const task of live?[verb,detail.length>30?detail.slice(0,29)+'…':detail].filter(Boolean):tasksDemo[index])tasks.append(node('i',task));
   const cargo=node('i','','cargo');
   const target=live?events[index][3]:null;
   const to=live?(target==='DSH'?3:target==='CodeArts'?1:2):(back?1:3);
   cargo.style.setProperty('--from',(from-1)*111.111+'%');cargo.style.setProperty('--to',(to-1)*111.111+'%');
   cargo.style.setProperty('--speed',delay*.8+'ms');
   const finish=live?(events[index][4]||(to===2?'已记录':'待查收')):end[index];
   cargo.append(node('span',live?verb:send[index]),node('em',finish));lane.append(tasks,cargo);
  }
 }
 function step(n){index=Math.min(events.length-1,Math.max(0,index+n));draw();}
 function start(){
  if(index===events.length-1)index=0;
  draw();play.textContent='暂停';
  timer=setInterval(()=>{if(!root.isConnected || document.hidden)return pause();step(1);if(index===events.length-1){clearInterval(timer);timer=null;play.textContent='播放';}},delay);
 }
 const speed=button('1×',()=>{delay=delay===4500?2250:4500;speed.textContent=delay===4500?'1×':'2×';if(timer){pause();start();}});
 controls.append(button('上一步',()=>{pause();step(-1);}),play,button('下一步',()=>{pause();step(1);}),speed);
 if(compact)board.append(lane);else board.append(status,lane,title,subtitle,controls);root.replaceChildren(board);draw();
 return pause;
}
export function mountStories(root){
 let stop;
 const tabs=node('div','','ag-controls'), screen=node('div');
 examples.forEach(([name,events],i)=>{
  const b=button(name,()=>{
   stop?.(); for(const t of tabs.children)t.setAttribute('aria-pressed',String(t===b));
   stop=playback(screen,events);
  });
  tabs.append(b);if(!i)b.onclick();
 });
 root.append(tabs,screen);
 window.addEventListener('hashchange',()=>stop?.());
}
