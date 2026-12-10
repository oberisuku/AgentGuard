'use strict';
const $ = id => document.getElementById(id);
let token = '', approvalToken = '', tab = 'approvals', timer, refreshing = false, deniedFilter = 'pending', deniedOffset = 0, deniedTotal = 0, lastTotal = 0;
const seen = new Set();
const selectedApprovals = new Set(), grantScopes = new Map();
const titles = { approvals: '待审批与历史', denied: '被拒操作', permissions: '会话权限', boundaries: '自动化边界', commands: '命令记录', setup: '上手指引' };
async function api(path, method = 'GET', body, approval = false) {
  if (!token) throw new Error('请先输入凭证并连接。');
  const headers = { 'Content-Type': 'application/json', 'X-AgentGuard-Token': token };
  if (approval && approvalToken) headers['X-AgentGuard-Approval'] = approvalToken;
  const response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(8000), cache: 'no-store' });
  const total = response.headers.get('X-Total-Count');
  if (total !== null) lastTotal = Number(total);
  const result = await response.json();
  if (!response.ok) throw new Error(`${response.status}：${result.detail ?? '请求未完成'}`);
  return result;
}
function text(tag, value, cls) { const n = document.createElement(tag); n.textContent = String(value ?? ''); if (cls) n.className = cls; return n; }
function button(label, action) {
  const n = text('button', label);
  n.addEventListener('click', async () => {
    n.disabled = true; $('status').textContent = '正在提交…';
    try { await action(); $('status').textContent = '已受理。'; await refresh(); }
    catch (e) { $('status').textContent = e.message; }
    finally { n.disabled = false; }
  }); return n;
}
async function decide(item, action) {
  const reason = action === 'reject' ? prompt('拒绝说明（可留空）', '') : '';
  if (reason === null || !confirm(`确认${action === 'confirm' ? '批准一次' : '拒绝'}申请 #${item.id}？`)) return;
  const result = await api(`/tasks/${encodeURIComponent(item.task_id)}/authorizations/${item.id}/confirm`, 'POST',
    { action, confirmed_by: approvalToken ? 'operator' : 'admin', one_time: action === 'confirm', reason }, true);
  if (result.warning) $('connection').textContent = result.warning;
}
function card(title, metadata, status) { const n = text('article', '', 'card'); n.append(text('strong', title), text('span', metadata, 'meta'), text('span', status, `badge ${status === 'pending' ? 'pending' : ''}`)); return n; }
function render(items) {
  const content = $('content'); content.replaceChildren();
  if (tab === 'denied') {
    const bar = text('div', '', 'filters');
    const sel = document.createElement('select');
    for (const [v, l] of [['pending', '待处理'], ['resolved', '已处理'], ['all', '全部']]) {
      const o = text('option', l); o.value = v; sel.append(o);
    }
    sel.value = deniedFilter;
    sel.addEventListener('change', () => { deniedFilter = sel.value; deniedOffset = 0; void refresh(); });
    bar.append(sel, text('span', `共 ${deniedTotal} 条 · 当前 ${deniedOffset + 1}-${deniedOffset + items.length}`, 'meta'));
    if (deniedOffset > 0) bar.append(button('上一页', () => { deniedOffset = Math.max(0, deniedOffset - 50); }));
    if (deniedOffset + items.length < deniedTotal) bar.append(button('下一页', () => { deniedOffset += 50; }));
    content.append(bar);
  }
  if (!items.length) {
    const msg = tab === 'denied'
      ? (deniedFilter === 'pending' ? '无待处理被拒操作。' : deniedFilter === 'resolved' ? '暂无已处理记录。' : '暂无被拒操作。')
      : '暂无记录。';
    content.append(text('p', msg, 'empty')); return;
  }
  for (const item of items) {
    let node;
    if (tab === 'approvals') {
      node = card(`#${item.id} · ${item.operation === 'read' ? '读取' : '写入'} · ${item.path}`, `任务 ${item.task_id} · 会话 ${item.session_id ?? '—'}`, item.status);
      node.append(text('p', item.reason));
      if (item.status === 'pending') {
        const selection = document.createElement('input'); selection.type = 'checkbox'; selection.dataset.approval = item.id;
        selection.checked = selectedApprovals.has(item.id);
        selection.addEventListener('change', () => selection.checked ? selectedApprovals.add(item.id) : selectedApprovals.delete(item.id));
        const label = text('label', '选择此申请', 'inline'); label.prepend(selection); node.append(label);
        const actions = text('div', '', 'actions'); actions.append(button('批准一次', () => decide(item, 'confirm')), button('拒绝并说明', () => decide(item, 'reject'))); node.append(actions);
      } else if (item.status === 'confirmed' && !item.consumed_at) {
        node.append(button('撤销授权', async () => { if (confirm('确认撤销此授权？')) await api(`/tasks/${encodeURIComponent(item.task_id)}/authorizations/${item.id}/revoke`, 'POST'); }));
      }
    } else if (tab === 'denied') {
      node = card(`#${item.id} · ${item.tool} · ${item.target}`, `任务 ${item.task_id ?? '未绑定'} · 会话 ${item.session_id}`, item.state);
      node.append(text('p', `${item.reason}；依据：${item.permission_basis}`));
      if (item.rule_ref) node.append(button(`查看规则 #${item.rule_ref.permission_id}`, () => selectTab('permissions')));
      if (item.state === 'pending') {
        const scope = document.createElement('select');
        for (const [value, label] of [['once','仅本次（120秒内）'],['session','本会话'],['task','本任务'],['long_term','长期（当前任务，直至撤销）']]) { const opt = text('option', label); opt.value = value; scope.append(opt); }
        scope.value = grantScopes.get(item.id) ?? 'once';
        scope.addEventListener('change', () => grantScopes.set(item.id, scope.value));
        const actions = text('div', '', 'actions'); actions.append(scope, button('放行', async () => {
          let detail = item;
          if (!$('targets').checked) {
            try {
              const list = await api(`/denied?id=${item.id}&include_targets=true`, 'GET', undefined, Boolean(approvalToken));
              detail = list.find(x => x.id === item.id);
            } catch (e) { detail = undefined; }
          }
          if (!detail || !detail.target || detail.target === '<目标已脱敏>') {
            // 抛错给外层 button()，保留失败提示且不触发“已受理”/刷新（P2）。
            throw new Error('无法读取真实目标（可能无管理权限或记录已变化），已中止放行，请重试。');
          }
          const label = scope.options[scope.selectedIndex]?.textContent || scope.value;
          if (!confirm(`确认放行记录 #${detail.id}？\n目标：${detail.target}\n操作：${detail.operation}\n作用域：${label}`)) return;
          await api(`/denied/${item.id}/resolve`, 'POST', { action:'allow', scope:scope.value });
        }), button('忽略', () => api(`/denied/${item.id}/resolve`, 'POST', { action:'ignore' }))); node.append(actions);
      }
    } else if (tab === 'permissions') {
      node = card(item.session_id, `绑定任务：${item.task_id}`, '已绑定');
      node.append(text('pre', JSON.stringify({ 来源规则:item.permissions, 授权记录:item.authorizations }, null, 2)));
    } else if (tab === 'commands') {
      node = card(`${item.tool} · ${item.decision}`, `会话 ${item.session_id} · ${new Date(item.timestamp*1000).toLocaleString()}`, item.managed ? '已纳管' : '仅观测');
      node.append(text('p', `风险特征：${(item.risk_tokens ?? []).join(', ') || '未命中'}`));
    } else {
      node = card(`#${item.id} · ${item.path}`, `任务 ${item.task_id} · 已用 ${item.uses}/${item.max_uses} · 到期 ${new Date(item.expires_at*1000).toLocaleString()}`, item.revoked ? '已撤销' : '生效中');
      if (!item.revoked) node.append(button('撤销边界及未消费授权', async () => { if (confirm('确认撤销？')) await api(`/automatic-boundaries/${item.id}`, 'DELETE'); }));
    }
    content.append(node);
  }
}
async function refresh() {
  if (!token || refreshing || document.hidden) return;
  refreshing = true;
  try {
    const targets = $('targets').checked;
    const approvals = await api(`/approvals?include_targets=${targets}`, 'GET', undefined, Boolean(approvalToken));
    const pendingApprovals = await api(`/approvals?status=pending&include_targets=${targets}`, 'GET', undefined, Boolean(approvalToken));
    const pending = pendingApprovals; $('count').textContent = pending.length;
    const fresh = pending.filter(x => !seen.has(x.id));
    pending.forEach(x => seen.add(x.id));
    if (fresh.length && !$('approval-dialog').open) { $('dialog-summary').textContent = `${fresh.length} 条新申请。任务：${fresh[0].task_id}，会话：${fresh[0].session_id}`; $('approval-dialog').showModal(); }
    if (tab === 'approvals') render(approvals);
    else if (tab !== 'setup') {
      if (tab === 'denied') {
        const q = `/denied?limit=50&offset=${deniedOffset}&include_targets=${targets}`
          + (deniedFilter === 'all' ? '' : `&state=${deniedFilter}`);
        const data = await api(q);
        deniedTotal = lastTotal;
        render(data);
      } else {
        render(await api(tab === 'permissions' ? '/session-permissions' : tab === 'commands' ? '/command-records' : '/automatic-boundaries'));
      }
    }
    $('connection').textContent = `已连接 · ${new Date().toLocaleTimeString()}`;
  } catch (error) { $('status').textContent = error.message; }
  finally { refreshing = false; }
}
function selectTab(value) { tab = value; $('heading').textContent = titles[tab]; $('panel').hidden = tab === 'setup'; $('setup').hidden = tab !== 'setup'; $('boundary-form').hidden = tab !== 'boundaries'; document.querySelectorAll('[data-tab]').forEach(n => n.classList.toggle('active', n.dataset.tab === tab)); void refresh(); }
document.querySelectorAll('[data-tab]').forEach(n => n.addEventListener('click', () => selectTab(n.dataset.tab)));
$('connect').addEventListener('submit', e => { e.preventDefault(); token = $('token').value.trim(); approvalToken = $('approval-token').value.trim(); $('token').value = ''; $('approval-token').value = ''; seen.clear(); selectedApprovals.clear(); grantScopes.clear(); clearInterval(timer); void refresh(); timer = setInterval(refresh, 2000); });
$('disconnect').addEventListener('click', () => { token = ''; approvalToken = ''; clearInterval(timer); seen.clear(); selectedApprovals.clear(); grantScopes.clear(); $('approval-dialog').close(); $('content').replaceChildren(text('p','已断开，凭证已清除。','empty')); $('connection').textContent = '尚未连接'; $('count').textContent = '0'; });
$('refresh').addEventListener('click', refresh); $('targets').addEventListener('change', refresh);
$('dialog-view').addEventListener('click', () => { $('approval-dialog').close(); selectTab('approvals'); }); $('dialog-close').addEventListener('click', () => $('approval-dialog').close());
$('create-boundary').addEventListener('submit', async e => { e.preventDefault(); const data = Object.fromEntries(new FormData(e.target)); data.max_uses = Number(data.max_uses); data.ttl_seconds = Number(data.ttl_seconds); if (!confirm('确认授权此范围在次数及时效内自动批准？')) return; try { await api('/automatic-boundaries','POST',data); await refresh(); } catch(error) { $('status').textContent = error.message; } });
selectTab(Object.hasOwn(titles, location.hash.slice(1)) ? location.hash.slice(1) : 'approvals');

$('bulk-approve').addEventListener('click', async () => {
  const chosen = [...selectedApprovals];
  if (!chosen.length || !confirm(`确认批准所选 ${chosen.length} 条申请各一次？`)) return;
  $('status').textContent = '正在提交所选申请…';
  try {
    const list = await api('/approvals', 'GET', undefined, Boolean(approvalToken));
    let accepted = 0;
    for (const item of list.filter(x => chosen.includes(x.id) && x.status === 'pending')) {
      await api(`/tasks/${encodeURIComponent(item.task_id)}/authorizations/${item.id}/confirm`, 'POST',
        {action:'confirm',one_time:true,confirmed_by:approvalToken?'operator':'admin'},true);
      accepted++;
      selectedApprovals.delete(item.id);
    }
    $('status').textContent = `已受理 ${accepted} 条；其余申请可能已处理或到期。`;
    await refresh();
  } catch(error) { $('status').textContent = error.message; await refresh(); }
});
