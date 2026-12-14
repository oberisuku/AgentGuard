import { askUser } from './dialog.js';
import { playback } from './story.js';
import { copyButton } from './experience.js';
import { apiClient } from './api.js';

const labels = {
  resume:'恢复协作',intent:'登记工作', ask:'请求成果', confirm:'确认信息', review:'请求复核', delegate:'委托任务',
  accept:'已接受', decline:'已拒绝', revise:'建议修订', reply:'已回复', pending:'待回应',
  delivered:'已交付', cancelled:'已取消', fetch:'已获取', adopt:'已采用', check:'已反馈复核',
  publish:'发布成果', correct:'更正交付', withdraw:'撤回成果', changed:'版本变更', free:'自由协作', lead:'CodeArts 主导', close:'结束协作',
  draft:'草案', defined:'定义已确定', implemented:'已实现 · 自报', standard:'公共规范',
  api:'接口', schema:'数据结构', function:'函数', text:'文档'
};
const el = (tag, text='', cls='') => {
  const n = document.createElement(tag);
  n.textContent = text;
  n.className = cls;
  return n;
};
function details(title,text) {
  const d=el('details');
  d.append(el('summary',title),el('p',text));
  return d;
}
function button(text, click, primary=false) {
  const b = el('button', text, primary ? '' : 'secondary');
  b.type = 'button';
  b.onclick = click;
  return b;
}
function select(items, current) {
  const n = el('select');
  for (const [value,name] of items) n.add(new Option(name,value));
  if (current) n.value = current;
  return n;
}

export function collaborationPage(notice) {
  let openPair,stopReplay,updates, timer, generation=0, selected='', page=0, content, last;
  const root = document.getElementById('collaboration');
  function reset() {
    updates?.abort();stopReplay?.();
    generation++;
    clearInterval(timer);
    root.classList?.remove('focused');
    selected = last = '';
    page = 0;
    root.replaceChildren();
  }
  function render(data) {
    stopReplay?.();
    content.replaceChildren();
    const s = data.rooms.find(x=>x.id === selected) || data.rooms[0];
    if (!s) {
      content.append(el('h3','等待组建第一个协作任务'),
        el('p','先在同一工作区接入 CodeArts 与 DSH，再选择两个已绑定的会话。'));
      return;
    }
    selected = s.id;
    const top = el('div','','co-row');
    const picker = select(data.rooms.map(x=>[x.id,x.goal+(x.closed?' · 已结束':'')]),selected);
    picker.onchange=()=>{ selected=picker.value; render(data); };
    top.append(picker,copyButton('请通过 AgentGuard 查询当前任务并推进你的分工。任务目标：'+s.goal,'复制开发指令'),el('strong',s.closed?'已结束':s.lead?'CodeArts 主导':'自由协作'));
    if (!s.closed && s.id!=='sample') {
      for (const op of [s.lead?'free':'lead','close']) {
        top.append(button(labels[op],async()=>{
          if(op==='close' && !await askUser('结束后双方凭证失效，保留历史记录。')) return;
          const r=await apiClient.post('/collaboration/'+s.id+'/mode/'+op,{});
          if(!r.ok) notice(r.error.message);
          await refresh();
        }));
      }
    }
    const versions=Object.values(s.versions);
    const uses=Object.values(s.uses);
    const requests=Object.values(s.requests);
    const waiting=requests.filter(r=>r.status==='pending');
    const pending=waiting.length;
    const stale=uses.filter(u=>u.stale);
    const affected=versions.filter(v=>v.current && v.blocked_by?.length);
    const delivered=requests.some(r=>r.action==='delegate'&&r.status==='delivered');
    const phase=s.closed?'已结束':s.rebind?'需重新配对':stale.length||affected.length?'变更复核':pending?'等待回应':
      requests.some(r=>r.status==='accept')?'开发中':delivered?'已交付 · 可验收':
      versions.length?'成果联调':Object.keys(s.intents).length?'分工中':'等待登记';
    const hero=el('div','','co-hero');
    hero.append(el('small','协作任务　 /　'+phase),el('h2',s.goal),
      el('p','当前成果 '+versions.filter(v=>v.current).length+' 项　 ·　待回应 '+pending+' 条　 ·　受影响成果 '+affected.length+' 项'),
      details('技术详情','任务编号 '+s.id+'\nCodeArts 会话 '+s.sessions.CodeArts+'\nDSH 会话 '+s.sessions.DSH));
    const tabs=el('div','','co-row');
    ['任务总览','协作消息','共享成果'].forEach((t,i)=>tabs.append(button(t,()=>{page=i;render(data);},i===page)));
    const actions=s.events.filter(e=>e.action!=='intent');
    const replay=el('div');
    const timeline=actions.map(e=>[e.actor,labels[e.action]||e.action,
      (e.title||e.text||s.versions[e.ref]?.title||'').slice(0,150),e.target,
      e.target&&s.events.some(x=>x.actor===e.target&&x.ref===e.id)?'已回应':undefined]);
    if(timeline.length) {
      tabs.append(button('回放协作',()=>{
        if(replay.children.length){stopReplay?.();replay.replaceChildren();return;}
        stopReplay=playback(replay,timeline,true,false,s.id==='sample');
      }));
      const [who,what]=timeline.at(-1);
      hero.append(el('p','最近动态　'+who+' · '+what,'co-last'));
    }
    const stages=el('div','','co-stages');
    const level=s.closed?4:waiting.some(r=>r.action==='review')?3:pending?1:affected.length||stale.length?2:requests.some(r=>r.status==='accept')?2:
      delivered?3:Object.keys(s.intents).length?1:0;
    ['已组队','分配工作','开发与复核','交付验收','已结束'].forEach((v,i)=>stages.append(el('span',v,i<=level?'lit':'')));
    hero.append(stages);
    tabs.append(button('专注展示',()=>root.classList.toggle('focused')));
    content.append(top,hero,tabs,replay);
    if(s.rebind&&!s.closed) content.append(el('p','会话已经变化，请确认接替原分工的新会话。','co-alert'),button('恢复协作',()=>openPair(s)));
    if(page===0) {
      for(const issue of s.issues||[]) content.append(el('p',issue,'co-alert'));
      for(const u of stale) content.append(el('p',u.actor+' 需要复核 '+s.versions[u.latest].title+' v'+s.versions[u.latest].version,'co-alert'));
      if(pending) content.append(el('h3','等待 Agent 回应'));
      const requestCard=r=>{
        const card=el('article','',r.status==='pending'?'co-box co-pending':'co-box');
        card.append(el('strong',r.actor+' → '+r.target+'　'+labels[r.action]+' · '+labels[r.status]),
          el('p',r.text.slice(0,100)+(r.text.length>100?'…':'')));
        if(r.text.length>100) card.append(details('完整请求',r.text));
        if(r.result) card.append(el('small','交付成果　'+s.versions[r.result].title));
        return card;
      };
      for(const r of waiting) content.append(requestCard(r));
      const branches=el('div','','co-branches');
      branches.setAttribute?.('aria-hidden','true');
      const lane=el('div','','ag-lane '+(actions.at(-1)?.actor==='DSH'?'reverse':'forward'));
      lane.append(el('b','CodeArts'),el('span','AgentGuard'),el('b','DSH'));
      if(timeline.length && typeof window!=='undefined'){
        lane.className='recent-flow';
        playback(lane,timeline,true,true,s.id==='sample');
        content.append(lane);
      }
      const grid=el('div','','co-grid');
      for(const name of ['CodeArts','DSH']) {
        const box=el('article','','co-box');
        const work=s.intents[name]||'尚未登记工作';
        const recent=[...s.events].reverse().find(e=>e.actor===name);
        const brief=recent?(labels[recent.action]||recent.action)+' · '+(recent.title||s.versions[recent.ref]?.title||'协作记录已更新'):work.split('\n')[0].slice(0,85);
        const latest=versions.filter(v=>v.current&&v.actor===name).at(-1);
        box.append(el('strong',name+(s.lead===name?' · 主导':'')),
          el('p',brief),
          ...(recent||work.includes('\n')||work.length>85?[details('完整分工',work)]:[]),
          ...(latest?[el('p','最近交付　'+latest.title+' v'+latest.version)]:[]),
          el('small','配对后成功操作回执 '+(s.activity?.[name]??'暂无')),
          el('small','已发布 '+versions.filter(v=>v.current&&v.actor===name).length+' 项　已采用 '+uses.filter(u=>u.actor===name).length+' 项'));
        grid.append(box);
      }
      content.append(grid);
      const map=el('div','','co-map');
      const listView=el('div','','co-map list');
      const current=Object.entries(s.versions).filter(([,v])=>v.current).map(([id,v])=>({...v,id})).reverse();
      const referenced=new Set(current.flatMap(v=>v.inputs||[]));
      const go=v=>{page=2;render(data);document.getElementById('co-version-'+v.id)?.scrollIntoView?.({block:'center'});};
      for(const v of current) {
        const item=button(v.title+' v'+v.version+' · '+v.actor+'　 ·　'+(v.at?new Date(v.at*1000).toLocaleString():'时间未知')+(v.blocked_by?.length?' · 待复核':''),()=>go(v));
        if(v.blocked_by?.length)item.className='secondary co-review';
        listView.append(item);
        if(referenced.has(v.id)&&!v.blocked_by?.length)continue;
        const refs=(v.inputs||[]).map(id=>s.versions[id]).filter(Boolean);
        const path=refs.map(p=>p.title+' v'+p.version).join('、');
        const label=(path?path+' → ':'')+v.title+' v'+v.version+' · '+v.actor+(v.blocked_by?.length?' · 待复核':'');
        const link=button(label,()=>go(v));
        if(v.blocked_by?.length) link.className='secondary co-review';
        const row=el('div','','co-edge');
        if(refs.length){
          const sources=el('div','','co-sources');
          for(const p of refs)sources.append(button(p.title+' v'+p.version,()=>go(p)));
          const arrow=el('span','→','co-arrow');
          row.append(sources,arrow);
          link.setAttribute?.('aria-label',label);
          link.textContent=v.title+' v'+v.version+' · '+v.actor+(v.blocked_by?.length?' · 待复核':'');
        }
        row.append(link);map.append(row);
      }
      if(map.children.length) {
        const toggle=button('依赖视图',()=>{
          const list=map.hidden=!map.hidden;listView.hidden=!list;
          toggle.textContent=list?'依赖视图':'列表视图';
        });
        const heading=el('div','','co-row');heading.append(el('h3','成果与依赖'),toggle);
        map.hidden=true;content.append(heading,map,listView);
      }
      if(s.id!=='sample' && !s.closed && Object.keys(s.intents).length===2) {
        const advice=el('div','','ai-output');
        const panel=el('section','','ai-panel');
        panel.append(el('h3','✦　AI 协作分析'),el('p','结合当前成果、版本依赖与采用记录评估分工。建议仅供参考。'));
        const analyze=button('AI 总结与风险分析',async()=>{
          if(!await askUser('允许本次向已配置的模型发送任务目标、双方工作说明、当前成果的发布方、类型、阶段与版本号，成果编号、引用关系、委托交付状态、采用和待复核记录？不发送消息或成果正文。')) return;
          analyze.disabled=true;advice.textContent='正在分析协作记录…';
          const r=await apiClient.post('/collaboration/'+s.id+'/analysis',{include_progress:true});
          analyze.disabled=false;
          if(!r.ok || r.data.status!=='suggestion') {
            const reason=r.ok?r.data.reason:r.error?.message;
            advice.replaceChildren(el('strong','协作记录摘要 · 未使用 AI'),el('p',reason||'模型暂不可用'),
              el('p',phase+' · 待回应 '+pending+' 条 · 受影响 '+affected.length+' 项'),
              ...['CodeArts','DSH'].map(a=>el('p',a+' · '+s.intents[a].split('\n')[0].slice(0,80)+' · 当前成果 '+versions.filter(v=>v.actor===a&&v.current).length+' 项')),
              el('p',s.issues?.join(' ')||'暂无额外规则提醒'));
            return;
          }
          advice.replaceChildren();
          for(const [key,label] of Object.entries({summary:'项目进展',division:'分工评价',relation:'成果依赖',potential_conflict:'风险提示',next_step:'下一步建议'})){
            const card=el('article');
            card.append(el('strong',label),el('p',r.data[key]||'暂无足够依据'));
            advice.append(card);
          }
        });
        panel.append(analyze,advice);content.append(panel);
      }
      if(requests.some(r=>r.status!=='pending')) content.append(el('h3','双方如何协作'));
      if(!requests.length) content.append(el('p','等待首次请求。客户端可通过 MCP 查询项目并发起协作。'));
      for(const r of requests.reverse()) if(r.status!=='pending') content.append(requestCard(r));
    } else if(page===1) {
      for(const e of [...s.events].reverse()) {
        const item=el('article','','co-box co-'+e.actor);
        item.append(el('small',new Date(e.at*1000).toLocaleString()),
          el('strong',e.actor+' · '+labels[e.action]),el('p',e.text),
          details('技术详情','事件 '+e.id+(e.ref?'　关联 '+e.ref:'')+(e.old_result?'　交付 '+e.old_result+' → '+e.result:'')));
        content.append(item);
      }
    } else {
      if(!versions.length) content.append(el('p','暂无共享成果'));
      for(const v of versions.reverse()) {
        const box=el('article','','co-box');
        box.id='co-version-'+v.id;
        if(v.blocked_by?.length) box.append(el('p','上游已变化，需复核并重新交付','co-alert'));
        for(const id of v.inputs||[]) {
          const p=s.versions[id];
          if(p) box.append(button('引用 '+p.title+' v'+p.version,()=>
            document.getElementById('co-version-'+id)?.scrollIntoView?.({block:'center'})));
        }
        box.append(el('small',v.actor+' · '+labels[v.kind]+' · '+labels[v.stage]+(v.withdrawn?' · 已撤回':v.current?'':' · 历史版本')),
          el('h3',v.title+' v'+v.version),el('p',v.text),
          ...(v.changes||[]).map(line=>el('p',line,'co-alert')),
          el('small','来源 '+(v.source||'未提供')+'　已获取 '+(v.fetched.join('、')||'无')),
          details('技术详情','版本编号 '+v.id+'　摘要 SHA-256 '+v.sha256));
        content.append(box);
      }
    }
  }
  async function refresh() {
    const seq=++generation;
    const res=await apiClient.get('/collaboration');
    if(seq!==generation) return;
    if(!res.ok) { clearInterval(timer); notice(res.error.message); return; }
    const value=JSON.stringify(res.data);
    if(last!==value){
      const changed=last && selected && res.data.rooms.find(room=>room.id===selected);
      if(changed){
        const prev=JSON.parse(last).rooms.find(room=>room.id===selected);
        const event=changed.events.at(-1);
        if(event && prev && prev.events.at(-1)?.id!==event.id && ['delegate','ask','confirm','review','publish','reply'].includes(event.action)){
          const banner=el('div','协作更新 · '+event.actor+' '+labels[event.action],'co-toast');
          banner.setAttribute?.('role','status');
          root.append(banner);
          setTimeout(()=>banner.remove(),6200);
        }
      }
      last=value;render(res.data);
    }
    return res.data;
  }
  async function open(admin) {
    reset();
    if(!admin) { root.append(el('p','请使用网页管理身份。')); return; }
    const head=el('div','','co-row');
    const form=el('div','','co-box');
    form.hidden=true;
    content=el('div');
    openPair=async previous=>{
      const data=await refresh();
      if(!data) return;
      const options=data.sessions.map((s,i)=>[s.session_id,(s.observed||'会话')+' · '+(s.host||'本机')+' · '+(s.conversation_title||(s.bound_at?'接入于 '+new Date(s.bound_at*1000).toLocaleString():'会话 '+(i+1)))+' · '+(s.workspace_root||'')]);
      const suggestion=data.candidates?.[0];
      const a=select(options,suggestion?.codearts[0]||data.sessions.find(s=>s.observed==='codearts')?.session_id);
      const b=select(options,suggestion?.dsh[0]||data.sessions.find(s=>s.observed==='dsh')?.session_id||options[1]?.[0]);
      const mode=select([['lead','CodeArts 主导'],['free','自由协作']],previous&&!previous.lead?'free':'lead');
      mode.disabled=!!previous;
      const goal=el('input');
      if(previous){goal.value=previous.goal;goal.readOnly=true;}
      goal.placeholder='工作目标，如开发登录功能';
      form.hidden=false;
      const feedback=el('p');
      feedback.setAttribute?.('role','status');
      feedback.hidden=true;
      form.replaceChildren(el('small',suggestion?'根据同一目录最近的宿主事件预选，请核实会话后创建。':'请核实会话与宿主后配对。'),
        goal,mode,el('label','CodeArts 会话'),a,el('label','DSH 会话'),b,
        button(previous?'确认接替并重发配对密钥':'创建协作任务',async e=>{
          const submit=e.currentTarget;
          if(submit.disabled)return;
          const body={goal:goal.value,codearts:a.value,dsh:b.value,lead:mode.value==='lead',resume:previous?.id};
          submit.disabled=true;
          feedback.hidden=true;
          let r;
          try{
            if(previous&&!await askUser('新会话将获得历史分工和成果，原密钥将失效。确认接替？'))return;
            if(!submit.isConnected)return;
            feedback.hidden=false;
            feedback.textContent='正在提交，请勿关闭页面…';
            r=await apiClient.post('/collaboration',body);
          }catch{
            feedback.hidden=false;
            feedback.textContent='无法确认提交结果，请刷新任务状态后再操作。';
            return;
          }finally{submit.disabled=false;}
          if(!submit.isConnected)return;
          if(!r.ok){
            const code=r.error?.code;
            feedback.textContent=({E_COLLAB_WORKSPACE:'请核对原工作区、设备和双方角色。',E_COLLAB_BINDING:'会话已失效，请重新打开恢复协作并选择当前会话。',E_COLLAB_STATE:'任务状态已变化，请刷新后核对。'})[code]||r.error?.message||'请核对目标和两个不同的会话。';
            if(code)feedback.textContent+=' ('+code+')';
            return;
          }
          selected=r.data.id;
          form.replaceChildren(el('strong','请分别配置到对应客户端。密钥只显示一次。'),
            copyButton(selected,'复制任务编号'),
            copyButton(JSON.stringify({room:selected,keys:r.data.keys}),'复制本机助手配置（含双方密钥）'),
            ...Object.entries(r.data.keys).map(([k,v])=>copyButton(v,'复制 '+k+' 配对密钥')),
            button('已保存，隐藏密钥',()=>{form.replaceChildren();form.hidden=true;}));
          await refresh();
        },true),button('取消',()=>{form.hidden=true;}),feedback);
    };
    if(document.documentElement?.hasAttribute('data-demo'))head.append(el('h2','协同中心 · 示例空间'));else head.append(el('h2','协同中心'),button('配对会话',()=>openPair(null),true),button('刷新',()=>refresh()));
    root.append(head,form,content);
    if(typeof window!=='undefined'){
      updates=new AbortController();
      const signal=updates.signal;
      void (async()=>{
        while(!signal.aborted){
          const result=await apiClient.get('/collaboration/updates',{},signal);
          if(!result.ok||signal.aborted)return;
          if(result.data?.changed&&!document.hidden)await refresh();
          else if(result.data?.changed!==false)return;
        }
      })();
    }
    timer=setInterval(()=>{if(!document.hidden) void refresh();},5000);
    await refresh();
  }
  return {reset,open};
}
