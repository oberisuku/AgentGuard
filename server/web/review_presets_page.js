import { askUser } from './dialog.js';
import { apiClient } from './api.js';

const actions = { allow: '放行', ask: '询问', deny: '拦截' };
const splitEntries = value => [...new Set(value.split(/[,，\r\n]+/).map(item => item.trim().toLowerCase()).filter(Boolean))];

function element(tag, label = '') {
  const node = document.createElement(tag);
  node.textContent = label;
  return node;
}

function field(label, input) {
  const node = element('label', label);
  node.append(input);
  return node;
}

function choice(options, value) {
  const select = element('select');
  for (const [id, label] of Object.entries(options)) {
    const option = element('option', label);
    option.value = id;
    select.append(option);
  }
  select.value = value;
  return select;
}

function entries(label, values) {
  const input = element('textarea');
  input.rows = 5;
  input.value = values.join('\n');
  return [field(label, input), input];
}

function button(label, handler) {
  const node = element('button', label);
  node.type = 'button';
  node.addEventListener('click', handler);
  return node;
}

export function reviewPresetsPage(onError) {
  const root = document.querySelector('#review-presets-content');
  let version = 0;

  async function open(isAdmin) {
    const ticket = ++version;
    root.replaceChildren(element('p', isAdmin ? '正在加载审核配置…' : '需要管理凭证。'));
    if (!isAdmin) return;
    const responses = await Promise.all([
      apiClient.get('/review-presets'), apiClient.get('/review-presets/sessions'),
      apiClient.get('/policy/command-guard'),
    ]);
    if (version !== ticket) return;
    const failed = responses.find(response => !response.ok);
    if (failed) {
      root.replaceChildren();
      onError(failed.error.message);
      return;
    }
    const [config, sessions, commandPolicy] = responses.map(response => response.data);
    const status = element('p');
    status.setAttribute('role', 'status');

    function submission(send, done) {
      return async event => {
        event.preventDefault();
        const submit = event.submitter;
        if (submit.disabled) return;
        submit.disabled = true;
        status.textContent = '';
        try {
          const result = await send();
          if (version !== ticket || !result) return;
          if (!result.ok) onError(result.error.message);
          else {
            onError('');
            status.textContent = '已保存。';
            done?.(result.data);
          }
        } finally {
          submit.disabled = false;
        }
      };
    }

    const sessionForm = element('form');
    const sessionSelect = choice(Object.fromEntries(sessions.map(item => [
      item.session_id, (item.conversation_title || item.session_id) + ' · ' + item.task_id,
    ])), sessions[0]?.session_id);
    const presets = [...config.builtins, ...config.presets];
    const active = choice(Object.fromEntries(presets.map(item => [item.id, item.label])), sessions[0]?.preset);
    sessionSelect.addEventListener('change', () => {
      active.value = sessions.find(item => item.session_id === sessionSelect.value)?.preset ?? 'moderate';
    });
    sessionForm.append(element('h2', '会话审核'), field('会话', sessionSelect), field('预设', active),
      element('button', '应用到会话'));
    sessionForm.hidden = sessions.length === 0;
    sessionForm.addEventListener('submit', submission(async () => {
      if (active.value === 'off' && !await askUser('关闭当前会话的审核及操作审计？')) return undefined;
      const result = await apiClient.put('/review-presets/sessions/' + encodeURIComponent(sessionSelect.value),
        { preset: active.value });
      if (result.ok) sessions.find(item => item.session_id === sessionSelect.value).preset = active.value;
      return result;
    }));

    const configurationForm = element('form');
    const [riskLabel, riskTools] = entries('风险工具名单（每行一个工具名）', config.risk_tools);
    const [blacklistLabel, blacklistTools] = entries('黑名单工具（每行一个工具名）', config.blacklist_tools);
    const custom = element('div');
    const edits = new Set();
    function addPreset(preset = { id: '', label: '', risk: 'ask', blacklist: 'deny', readonly: false }) {
      const row = element('fieldset');
      const id = element('input');
      id.required = true;
      id.pattern = '[a-z][a-z0-9_\\-]{0,39}';
      id.value = preset.id;
      id.readOnly = Boolean(preset.id);
      const label = element('input');
      label.required = true;
      label.maxLength = 40;
      label.value = preset.label;
      const risk = choice(actions, preset.risk);
      const blacklist = choice(actions, preset.blacklist);
      const readonly = element('input');
      readonly.type = 'checkbox';
      readonly.checked = preset.readonly;
      const read = () => ({
        id: id.value.trim(), label: label.value.trim(), risk: risk.value,
        blacklist: blacklist.value, readonly: readonly.checked,
      });
      edits.add(read);
      row.append(field('预设 ID', id), field('名称', label), field('风险操作', risk),
        field('黑名单操作', blacklist), field('仅只读', readonly),
        button('删除', () => { edits.delete(read); row.remove(); }));
      custom.append(row);
    }
    config.presets.forEach(addPreset);
    configurationForm.append(element('h2', '工具名单与自定义预设'), riskLabel, blacklistLabel, custom,
      button('新增预设', () => addPreset()), element('button', '保存工具名单与预设'));
    configurationForm.addEventListener('submit', submission(() => apiClient.put('/review-presets', {
      risk_tools: splitEntries(riskTools.value),
      blacklist_tools: splitEntries(blacklistTools.value),
      presets: [...edits].map(read => read()),
    }), () => void open(isAdmin)));

    const commandForm = element('form');
    const policy = commandPolicy;
    const [commandRiskLabel, commandRisk] = entries('风险命令特征（每行一个）', policy.ask_tokens);
    const [commandBlacklistLabel, commandBlacklist] = entries('黑名单命令特征（每行一个）', policy.deny_tokens);
    commandForm.append(element('h2', '命令特征名单'), commandRiskLabel, commandBlacklistLabel,
      element('button', '保存命令名单'));
    commandForm.addEventListener('submit', submission(() => apiClient.put('/policy/command-guard', {
      policy: { ...policy, ask_tokens: splitEntries(commandRisk.value), deny_tokens: splitEntries(commandBlacklist.value) },
      updated_by: 'web',
    }), updated => Object.assign(policy, updated)));

    root.replaceChildren(status, sessionForm, configurationForm, commandForm);
  }

  return { open, reset() { version++; } };
}
