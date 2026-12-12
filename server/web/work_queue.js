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

function entry(title, detail, action) {
  const card = node('article');
  card.className = 'work-entry';
  const body = node('div');
  body.append(node('h3', title), node('p', detail));
  card.append(body);
  if (action) card.append(action);
  return card;
}

export async function renderWork(root, identity, onError, refresh) {
  const [workspaces, approvals, alerts, sessions] = await Promise.all([
    identity ? apiClient.get('/space/workspaces') : null,
    apiClient.get('/approvals/pending'),
    apiClient.get('/alerts', { status: 'unhandled' }),
    apiClient.get('/review-presets/sessions'),
  ]);
  if (!root.isConnected) return;
  const error = [workspaces, approvals, alerts].find(result => result && !result.ok);
  if (error) onError(error.error.message);
  const pending = approvals.data?.items ?? [];
  const contexts = await auditContexts('approval', pending.map(item => item.approval_id));
  if (!root.isConnected) return;
  const titles = new Map((sessions.data ?? []).map(item => [item.session_id, item.conversation_title]));
  const draftList = (workspaces?.data?.items ?? []).filter(item => !item.approved_at);
  const workspaceSection = section('工作区确认', draftList, item => {
    const approve = node('button', '确认工作区');
    approve.addEventListener('click', async () => {
      if (!window.confirm(`确认 ${item.workspace_root}？工作区内允许读，写入需经审批。`)) return;
      approve.disabled = true;
      const result = await apiClient.post(`/space/workspaces/${encodeURIComponent(item.id)}/approve`);
      if (result.ok) await refresh();
      else { onError(result.error.message); approve.disabled = false; }
    });
    return entry(item.conversation_title || item.workspace_root,
      [item.workspace_root, item.host, auditTime(item.last_seen)].filter(Boolean).join(' · '), approve);
  });
  const approvalSection = section('待审批', pending, item => {
    const context = contexts[item.approval_id];
    return entry(auditTitle(item, context), [auditOperation(item, context), auditTime(item.created_at)].join(' · '),
      link(identity?.can_approve === false ? '查看审批' : '核对并审批', `#/approvals/${item.approval_id}`));
  });
  const risks = { prompt_injection: '提示词注入', malicious_instruction: '恶意指令',
    credential_exfiltration: '凭证外传', other: '其他风险' };
  const alertSection = section('待处置告警', alerts.data?.items ?? [], item =>
    entry(titles.get(item.session_id) || '会话 …' + item.session_id.slice(-12),
      [risks[item.risk_type] ?? item.risk_type, auditTime(item.at)].join(' · '),
      link('查看告警', '#/alerts?' + new URLSearchParams({ session_id: item.session_id, alert_id: item.alert_id }))));
  root.replaceChildren(workspaceSection, approvalSection, alertSection);
  if (identity?.is_manager) await renderResources(root, onError, refresh);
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
          if (!window.confirm(`停用 ${member.name} 的${kind}？`)) return;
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
        if (!window.confirm('确认已核对该设备的共享来源及子目录？')) return;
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
        if (!window.confirm('停用后，该挂载的后续文件操作将被阻止。继续？')) return;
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
