import { apiClient } from './api.js';

const hosts = { codearts: 'CodeArts', dsh: 'DSH' };
const operations = { read: '读取文件', write: '写入文件', execute: '执行命令' };

export function auditTitle(item, context) {
  const title = context?.conversation_title;
  const fallback = item.session_id ? '会话 …' + item.session_id.slice(-12) : '未识别会话';
  const agent = item.agent ?? context?.agent;
  return `${hosts[agent] ?? agent ?? '未知宿主'} · ${title || fallback}`;
}

export function auditOperation(item, context) {
  const kind = item.operation ?? context?.operation;
  const operation = operations[kind] ?? '操作类型未记录';
  const tool = context?.tool ?? item.tool;
  if (kind === 'execute') return tool ? `${operation} · ${tool}` : operation;
  const target = context?.relative_target ?? item.target;
  return [operation, target, tool].filter(Boolean).join(' · ');
}

export function auditTime(value) {
  return Number.isFinite(value) ? new Date(value * 1000).toLocaleString() : '时间未记录';
}

export function auditReason(item) {
  const basis = item.reason ?? '';
  if (item.target_type !== 'tool') return basis || '拒绝依据不完整，需复核。';
  const match = /^readonly_task_command_action \((.*)\)$/.exec(basis);
  if(basis.includes(' · 提示：'))return basis.split(' · 提示：')[1]+' 请在发起方核对命令和执行目录。';
  const risk = match ? match[1] : basis;
  const descriptions = {
    unknown_action: '命令风险无法从已识别的特征确定，需要人工确认。',
    unparsable_action: '命令结构无法可靠解析，需要人工确认。',
    out_of_list_action: '命令工具不在受控名单内，按策略需要人工确认。',
  };
  const tokens = /^ask_tokens:\s*(.+)$/.exec(risk);
  const explanation = tokens ? `命中需审批的风险特征 · ${tokens[1]}`
    : descriptions[risk] ?? '此命令命中人工确认策略。';
  return match ? `当前任务为只读。 ${explanation}` : explanation;
}

export async function auditContexts(kind, ids) {
  if (!ids.length) return {};
  const result = await apiClient.post('/ui/audit-context', { kind, ids: ids.map(Number) });
  return result.ok ? result.data.items : {};
}
