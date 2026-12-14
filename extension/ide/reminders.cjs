'use strict';
const { createHash } = require('node:crypto');
const decisions = { allow: '放行', ask: '等待审批', deny: '拦截' };
const frequencies = { every: '每次', first: '仅首次', high_risk_only: '高风险及首次' };
const short = value => String(value ?? '').replace(/[\x00-\x1f\x7f]/g, ' ').slice(0, 100);
function commandText(item) {
  return `命令 ${short(item.tool)} · ${item.command_guard === 'on' && item.in_guard_list ? '已纳管' : '未纳管（仅观测）'} · 风险特征：${(item.risk_tokens || []).map(short).join('、') || '无'} · 裁决：${decisions[item.decision] || '未知'}${item.status === 'result_recorded' ? ' · 执行回执已记录' : ''}（工具名/风险特征级）`;
}

function createReminders({ api, storage, notify, open, output }) {
  const states = new Map();
  const startedAt = Date.now() / 1000;
  async function poll({ scope, sessionId, current }) {
    if (!sessionId) return { preferences: [], commands: [] };
    const key = 'agentguard.reminders.' + createHash('sha256').update(scope + '\0' + sessionId).digest('hex');
    let state = states.get(key);
    if (!state) {
      const saved = storage?.get(key, {}) || {};
      state = { preferences: new Set(saved.preferences || []), first: new Set(saved.first || []), after: saved.after, initialized: false };
      states.set(key, state);
      if (states.size > 32) states.delete(states.keys().next().value);
    }
    const query = '&session_id=' + encodeURIComponent(sessionId);
    const [preferences, policy, commands] = await Promise.all([
      api('/notifications?type=preference&limit=100' + query), api('/policy/command-guard'),
      api('/notifications?type=command&limit=100' + query + (state.after === undefined ? '' : '&after_id=' + state.after)),
    ]);
    if (!current()) return null;
    // Continue older pending rules in bounded batches, while always checking the newest page.
    let preferenceCursor = state.preferenceCursor || preferences.next_cursor;
    for (let page = 1; preferenceCursor && page < 5; page++) {
      const older = await api('/notifications?type=preference&limit=100' + query + '&cursor=' + preferenceCursor);
      if (!current()) return null;
      preferences.items.push(...(older.items || []));
      preferenceCursor = older.next_cursor;
    }
    state.preferenceCursor = preferenceCursor;
    const fresh = [];
    const present = (message, section) => {
      output(message);
      fresh.push({ message, section });
    };
    for (const item of preferences.items || []) {
      if (item.agent !== 'codearts' || state.preferences.has(item.rule_ref)) continue;
      state.preferences.add(item.rule_ref);
      present(`执行后偏好提醒：本次按默认规则${decisions[item.default_behavior] || '处理'}了${item.operation === 'read' ? '读取' : '写入'}操作 · ${short(item.target)}。未确认不会改变默认规则。`, 'preferences');
    }
    const rows = [...(commands.items || [])].sort((a, b) => a.notification_id - b.notification_id);
    const logged = [];
    for (const item of rows) {
      if (state.after !== undefined && item.notification_id <= state.after) continue;
      state.after = Math.max(state.after || 0, item.notification_id);
      if (item.agent !== 'codearts') continue;
      const message = commandText(item);
      const firstKey = JSON.stringify([item.task_id, item.tool, item.policy_version, item.decision, [...(item.risk_tokens || [])].sort()]);
      const first = !state.first.has(firstKey);
      state.first.add(firstKey);
      const highRisk = item.destructive || ['ask', 'deny'].includes(item.decision)
        || (item.risk_tokens || []).some(token => [...(policy.deny_tokens || []), ...(policy.ask_tokens || [])].includes(token));
      // Initial history remains visible, but opening/reloading the IDE must not replay old toasts.
      const recent = state.initialized || Number(item.occurred_at) >= startedAt;
      const enabled = policy.reminder_frequency === 'every'
        || (policy.reminder_frequency === 'first' ? first : first || highRisk);
      if (recent && enabled) present(message, 'operations');
      else output(message);
      logged.push({ ...item, message });
    }
    state.after ??= 0;
    state.initialized = true;
    await storage?.update(key, { preferences: [...state.preferences], first: [...state.first], after: state.after });
    if (!current()) return null;
    for (const item of fresh.slice(0, 3)) {
      const action = item.section === 'preferences' ? '打开偏好设置' : '查看命令记录';
      void Promise.resolve(notify(item.message, action)).then(choice => {
        if (choice === action && current()) return open(item.section);
      }).catch(() => {});
    }
    if (fresh.length > 3) void Promise.resolve(notify(`另有 ${fresh.length - 3} 项提醒，已记入 AgentGuard 提醒输出。`, '查看提醒记录'))
      .then(choice => { if (choice === '查看提醒记录' && current()) output.show?.(); }).catch(() => {});
    return { preferences: [...new Map((preferences.items || []).map(item => [item.rule_ref, item])).values()], commands: logged, policy,
      summary: `命令纳管=${policy.guardCommands ? '开' : '关'} · 名单：${(policy.commandGuardList || []).map(short).join('、')} · 提醒：${frequencies[policy.reminder_frequency] || '按策略'}` };
  }
  return { poll };
}
module.exports = { createReminders, commandText };
