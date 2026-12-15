import { assessment } from './security_pages.js';
import { askUser } from './dialog.js';
import { mountSignal } from './signal_motion.js';
import { icon } from './icons.js';
import { apiClient } from './api.js';
import { auditContexts, auditOperation, auditTime, auditTitle } from './audit_context.js';

function node(tag, text = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

function link(text, destination) {
  const element = node('a', text);
  element.href = destination;
  return element;
}

function section(title, items, render) {
  const group = node('section');
  group.className = 'panel work-section';
  group.append(node('h2', title));
  if (!items.length) group.append(node('p', '暂无'));
  for (const item of items) group.append(render(item));
  return group;
}

function ui(tag, cls, text = '') {
  const e = node(tag, text);
  e.className = cls;
  return e;
}
const riskTypes = { prompt_injection: '提示词注入', malicious_instruction: '恶意指令', credential_exfiltration: '凭证外传', other: '其他风险' };
const hosts = {codearts:'CodeArts', dsh:'DSH'};
const days = new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit'});
const clock = new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false});
function timestamp(at) {
  const time = ui('time','when','时间未记录');
  if (Number.isFinite(at)) {
    const dt = new Date(at * 1000);
    time.dateTime = dt.toISOString();
    time.title = auditTime(at);
    time.textContent = days.format(dt) + '  ' + clock.format(dt);
  }
  return time;
}

export function groupAssessments(items) {
  const judged = [];
  const unchecked = new Map();
  for (const item of items) {
    const reason = assessment(item);
    if (reason) {
      const key = JSON.stringify([item.session_id || item.alert_id,item.judge_status]);
      const group = unchecked.get(key) || {count:0, latest:item};
      group.count++;
      if (item.at > group.latest.at) group.latest=item;
      unchecked.set(key,group);
      continue;
    }
    judged.push(item);
  }
  return {unchecked,judged};
}

export async function renderWork(root, identity, onError, refresh, canReadAlerts = true) {
  const [spaces, approvals, alerts, sessions] = await Promise.all([
    identity ? apiClient.get('/space/workspaces') : null,
    apiClient.get('/approvals/pending'),
    canReadAlerts ? apiClient.get('/alerts', {status:'unhandled'}) : null,
    canReadAlerts ? apiClient.get('/review-presets/sessions') : null,
  ]);
  if (!root.isConnected) return;
  const pending = approvals.data?.items ?? [];
  const contexts = await auditContexts('approval',pending.map(i => i.approval_id));
  if (!root.isConnected) return;
  const titles = new Map((sessions?.data ?? []).map(s=>[s.session_id,s]));
  const categories = [
    {key:'review',title:'操作审批',label:'待审批',glyph:'FilePenLine',response:approvals},
    {key:'risk',title:'语义待核对',label:'待处置',glyph:'TriangleAlert',response:alerts},
    {key:'space',title:'工作区',label:'待确认',glyph:'FolderCheck',response:spaces},
  ].filter(c=>c.response);
  const incomplete = categories.filter(c=>!c.response.ok);
  if (incomplete.length) onError(incomplete.map(c=>c.title).join('、')+'未能加载，下面仅展示已返回的记录。'+incomplete[0].response.error.message);
  const rows = [];
  for (const item of pending) {
    const ctx = contexts[item.approval_id];
    rows.push({kind:'review', at:item.created_at, title:ctx?.conversation_title || auditTitle(item,ctx),
      desc:auditOperation(item,ctx), host:item.agent ?? ctx?.agent, sid:item.session_id,
      action:link(identity?.can_approve === false?'查看详情':'核对审批','#/approvals/'+encodeURIComponent(item.approval_id))});
  }
  const {unchecked,judged}=groupAssessments(alerts?.data?.items ?? []);
  for (const item of judged) {
    const session = titles.get(item.session_id);
    rows.push({kind:'risk',at:item.at,title:riskTypes[item.risk_type] ?? item.risk_type,
      desc:session?.conversation_title || '会话 …' + item.session_id.slice(-12),sid:item.session_id,
      host:item.judge_status === 'judged_ai'?'华为云 AI':item.judge_status === 'judged_builtin_degraded'?'内置规则':'未判定',
      action:link('查看告警','#/alerts?'+new URLSearchParams({session_id:item.session_id,alert_id:item.alert_id}))});
  }
  for (const {count,latest:item} of unchecked.values()) {
    const sid=item.session_id;
    rows.push({kind:'risk',at:item.at,title:assessment(item)+' · '+count+' 条',
      desc:titles.get(sid)?.conversation_title || '会话 …'+sid.slice(-12),sid,
      host:'未判定',label:'待核对',action:link('查看会话记录','#/alerts?'+new URLSearchParams({session_id:sid}))});
  }
  for (const item of spaces?.data?.items ?? []) {
    if (item.approved_at) continue;
    const approve=node('button','确认工作区');
    approve.onclick=async()=>{
      if (!await askUser('确认 '+item.workspace_root+'？工作区内允许读，写入需经审批。')) return;
      approve.disabled=true;
      const result=await apiClient.post('/space/workspaces/'+encodeURIComponent(item.id)+'/approve');
      if (!root.isConnected) return;
      if (result.ok) await refresh(); else {onError(result.error.message);approve.disabled=false;}
    };
    rows.push({kind:'space',at:item.last_seen,title:item.conversation_title || '新工作区登记',desc:item.workspace_root,host:item.host,action:approve});
  }
  const more = categories.some(c=>c.response.data?.next_cursor);
  const all = {key:'all',title:'全部',label:'待处理事项'};
  // Load the artwork only when the inbox is used. The standalone demo inlines it.
  if (!document.documentElement.hasAttribute('data-demo') && !document.getElementById('ag-signal-style')) {
    const sheet = document.createElement('link');
    sheet.id = 'ag-signal-style';
    sheet.rel = 'stylesheet';
    sheet.href = './signal.css';
    document.head.append(sheet);
  }
  const hero=ui('section','signal');
  hero.setAttribute('aria-label','本次加载的待办数量');
  const inbox=ui('section','inbox');
  const tools=ui('div','filters'), tabs=ui('div','tabs'), find=ui('label','search'), search=node('input');
  search.type='search'; search.placeholder='搜索事项、来源或会话'; search.setAttribute('aria-label',search.placeholder);
  find.append(icon('Search'),search); tools.append(tabs,find);
  if (unchecked.size) inbox.append(node('p','本页按会话合并未判定消息，计为一项待核对。未判定不代表发现风险，已判定告警逐条展示。'));
  const grid=ui('div','queue'), head=ui('div','qrow qhead'), list=node('div'), foot=ui('div','qfoot');
  const sort=node('button','提交时间');sort.append(icon('ArrowDown')); sort.title='切换时间排序';
  head.append(node('span','事项与目标'),node('span','来源'),node('span','状态'),sort,node('span','操作'));
  grid.append(head,list); inbox.append(tools,grid,foot);
  let active='all', dir=-1, limit=8;
  const buttons=[];
  function draw() {
    const q=search.value.trim().toLocaleLowerCase();
    for (const b of buttons) b.setAttribute('aria-pressed', String(b.dataset.kind===active));
    const results=rows.filter(r=>(active==='all'||active===r.kind) && [r.title,r.desc,r.sid,r.host,hosts[r.host]].join(' ').toLocaleLowerCase().includes(q))
      .sort((a,b)=>dir*((a.at??0)-(b.at??0)));
    list.replaceChildren();
    for (const r of results.slice(0,limit)) {
      const cat=categories.find(c=>c.key===r.kind);
      const row=ui('article','qrow '+r.kind), left=ui('div','subject'), box=ui('span','glyph');
      box.append(icon(cat.glyph)); const text=node('div');text.append(node('h3',r.title),node('p',r.desc)); left.append(box,text);
      const source=ui('span','source',hosts[r.host]??r.host??'未记录');
      const chip=ui('span','chip',r.label || cat.label);
      r.action.className='qaction';
      r.action.replaceChildren(r.action.textContent,icon('ChevronRight'));
      row.append(left,source,chip,timestamp(r.at),r.action); list.append(row);
    }
    if(!results.length){
      const empty=ui('div','empty');
      const failed=incomplete.some(c=>active==='all'||active===c.key);
      empty.append(icon(q?'Search':failed?'CircleHelp':'CircleCheck'),node('h3',q?'没有匹配的事项':failed?'部分数据暂不可用':'当前没有待处理事项'),node('p',q?'请更换关键词或切换分类。':failed?'请稍后刷新重试。':'新请求会在刷新后显示。'));
      list.append(empty);
    }
    foot.replaceChildren(node('span','已显示 '+Math.min(limit,results.length)+' / '+results.length+' 项'+(more?' · 仅本页，完整列表请进入对应栏目':'')));
    if(results.length>limit){const next=ui('button','text-button','显示更多');next.onclick=()=>{limit+=8;draw()};foot.append(next);}
  }
  for(const cat of [all,...categories]){
    const total=cat===all, count=total?rows.length:rows.filter(r=>r.kind===cat.key).length;
    const value=(!total && !cat.response.ok)||(total&&incomplete.length)?'—':String(count)+((total?more:cat.response.data?.next_cursor)?'+':'');
    const metric=ui('button','metric '+cat.key), caption=node('span',total?cat.label:cat.title);
    caption.prepend(icon(total?'Inbox':cat.glyph)); metric.append(caption,node('b',value));hero.append(metric);
    const tab=ui('button','tab '+cat.key,cat.title);tab.append(node('small',value));tabs.append(tab);
    for(const b of [tab,metric]) {buttons.push(b); b.dataset.kind=cat.key; b.onclick=()=>{active=cat.key;limit=8;draw()};}
  }
  search.oninput=()=>{limit=8;draw()};
  sort.onclick=()=>{dir*=-1;sort.replaceChildren('提交时间',icon(dir===-1?'ArrowDown':'ArrowUp'));draw()};
  root.replaceChildren(hero,inbox);draw();
  mountSignal(hero);
  if (identity?.is_manager) {
    let storageRequested=false;
    const storage=ui('details','storage panel');storage.append(node('summary','共享存储与挂载确认'));root.append(storage);
    storage.addEventListener('toggle',()=>{if (storage.open && !storageRequested) {
      storageRequested=true;
      void renderResources(storage,onError,refresh).finally(()=>{storageRequested=!!storage.querySelector('section')});
    }});
  }
}

export async function renderGroup(root, onError, refresh) {
  const [members, policy] = await Promise.all([apiClient.get('/space/members'), apiClient.get('/space/policy')]);
  if (!root.isConnected) return;
  if (!members.ok || !policy.ok) {
    onError((!members.ok ? members : policy).error.message);
    return;
  }
  const issue = node('form');
  const name = node('input');
  name.required = true;
  name.maxLength = 100;
  const label = node('label', '新成员姓名');
  label.append(name);
  const credentials = node('div');
  issue.append(label, node('button', '为成员签发凭证'), credentials);
  issue.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = event.submitter;
    submit.disabled = true;
    try {
      const result = await apiClient.post('/space/members', { name: name.value.trim() });
      if (!result.ok) { onError(result.error.message); return; }
      credentials.replaceChildren(node('p', '凭证仅在此显示一次，请通过安全渠道交给本人。'));
      for (const [kind, token] of Object.entries(result.data.tokens)) {
        const field = node('label', kind === 'exec' ? 'IDE 执行令牌' : '网页管理令牌');
        const display = node('input');
        display.readOnly = true;
        display.value = token;
        field.append(display);
        credentials.append(field);
      }
      name.value = '';
    } finally { submit.disabled = false; }
  });
  const controls = node('form');
  const fields = {};
  for (const [key, title] of Object.entries({
    manager_approval: '工具审批须由组管理员完成',
    manager_rollback: '文件回滚须由组管理员完成',
    report_body: '允许组内客户端上报会话正文',
  })) {
    const checkbox = node('input');
    checkbox.type = 'checkbox';
    checkbox.checked = policy.data[key];
    fields[key] = checkbox;
    const caption = node('label', title);
    caption.prepend(checkbox);
    controls.append(caption);
  }
  const saved = node('p');
  saved.setAttribute('role', 'status');
  controls.append(node('button', '保存组织规则'), saved);
  controls.addEventListener('submit', async event => {
    event.preventDefault();
    const result = await apiClient.put('/space/policy',
      Object.fromEntries(Object.entries(fields).map(([key, checkbox]) => [key, checkbox.checked])));
    if (result.ok) saved.textContent = '组织规则已保存。';
    else onError(result.error.message);
  });
  const memberSection = section('成员与凭证', members.data.items, member => {
    const card = node('article');
    card.append(node('h3', member.name));
    for (const credential of member.credentials) {
      const kind = credential.kind === 'exec' ? 'IDE 执行令牌' : '网页管理令牌';
      const row = node('p', credential.revoked_at ? kind + ' · 已停用' : kind);
      if (!credential.revoked_at && !(member.manager && credential.kind === 'web')) {
        const revoke = node('button', '停用');
        revoke.type = 'button';
        revoke.addEventListener('click', async () => {
          if (!await askUser(`停用 ${member.name} 的${kind}？`)) return;
          const result = await apiClient.delete('/space/credentials/' + credential.credential_id);
          if (result.ok) await refresh();
          else onError(result.error.message);
        });
        row.append(' ', revoke);
      }
      card.append(row);
    }
    return card;
  });
  root.replaceChildren(issue, controls, memberSection);
  await renderResources(root, onError, refresh);
}

async function renderResources(root, onError, refresh) {
  const response = await apiClient.get('/space/resources');
  if (!root.isConnected) return;
  if (!response.ok) { onError(response.error.message); return; }
  const panel = node('section');
  panel.className = 'panel work-section';
  panel.append(node('h2', '共享存储与挂载确认'),
    node('p', '核对实际共享来源后，将各设备的挂载目录绑定到同一存储。'));
  const form = node('form');
  const name = node('input');
  name.required = true;
  name.maxLength = 100;
  const nameLabel = node('label', '共享存储名称');
  nameLabel.append(name);
  const sensitive = node('input');
  sensitive.type = 'checkbox';
  sensitive.checked = true;
  const sensitiveLabel = node('label', '文件路径区分大小写');
  sensitiveLabel.prepend(sensitive);
  form.append(nameLabel, sensitiveLabel, node('button', '登记共享存储'));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const result = await apiClient.post('/space/resources',
      { name: name.value.trim(), case_sensitive: sensitive.checked });
    if (result.ok) await refresh();
    else onError(result.error.message);
  });
  panel.append(form);
  for (const store of response.data.stores) {
    panel.append(node('p', store.name + ' · ' + store.id +
      (store.case_sensitive ? ' · 区分大小写' : ' · 忽略大小写')));
  }
  for (const mount of response.data.mounts) {
    const card = node('article');
    card.append(node('h3', mount.local_root), node('p', mount.source),
      node('p', '设备 ' + mount.host + ' · ' + mount.device_id.slice(0, 12) + ' · 成员 ' + mount.member_id),
      node('p', { pending: '待核验', approved: '已绑定', revoked: '已停用' }[mount.state]));
    if (mount.state === 'pending' || mount.state === 'revoked') {
      const mapping = node('form');
      const stores = node('select');
      stores.required = true;
      stores.append(node('option', '请选择经核实的共享存储'));
      stores.firstChild.value = '';
      for (const store of response.data.stores.filter(item => !item.revoked)) {
        const option = node('option', store.name);
        option.value = store.id;
        stores.append(option);
      }
      const label = node('label', '该挂载根在共享存储内的子目录，根目录留空');
      const prefix = node('input');
      if (mount.share_id) {
        stores.value = mount.share_id;
        stores.disabled = true;
        prefix.value = mount.prefix;
        prefix.readOnly = true;
      }
      label.append(prefix);
      mapping.append(stores, label, node('button', mount.state === 'revoked' ? '恢复原绑定' : '确认来源并绑定'));
      mapping.addEventListener('submit', async event => {
        event.preventDefault();
        if (!await askUser('确认已核对该设备的共享来源及子目录？')) return;
        const result = await apiClient.post('/space/resources/mounts/' + mount.id + '/approve',
          { share_id: stores.value, prefix: prefix.value.trim() });
        if (result.ok) await refresh();
        else onError(result.error.message);
      });
      card.append(mapping);
    }
    if (mount.state !== 'revoked') {
      const revoke = node('button', '停用此挂载绑定');
      revoke.addEventListener('click', async () => {
        if (!await askUser('停用后，该挂载的后续文件操作将被阻止。继续？')) return;
        const result = await apiClient.delete('/space/resources/mounts/' + mount.id);
        if (result.ok) await refresh();
        else onError(result.error.message);
      });
      card.append(revoke);
    }
    panel.append(card);
  }
  root.append(panel);
}
