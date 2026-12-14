// DOM/API double for the planning workflow; does not claim a browser/host acceptance.
import assert from 'node:assert/strict';

class Element {
  constructor(tag, text = '') { this.tagName = tag; this.textContent = text; this.children = []; this.events = new Map(); this.files = []; this.hidden = false; }
  append(...children) { for (const child of children) { child.parent = this; this.children.push(child); } }
  replaceChildren(...children) { this.children.forEach(child => { child.parent = null; }); this.children = []; this.append(...children); }
  addEventListener(type, action) { this.events.set(type, action); }
  setAttribute(name, value) { (this.attributes ??= new Map()).set(name, String(value)); }
  get value() { return this._value ?? (this.tagName === 'select' ? this.children[0]?.value ?? '' : ''); }
  set value(value) { this._value = String(value); }
  set selectedIndex(index) { this.value = this.children[index]?.value; }
  get isConnected() { return this === root || Boolean(this.parent?.isConnected); }
  async fire(type) { await this.events.get(type)?.({ preventDefault() {} }); await Promise.resolve(); }
}
const root = new Element('section');
globalThis.document = { getElementById: () => root, createElement: tag => new Element(tag) };
globalThis.window = { confirm: () => true };
const { apiClient } = await import('../web/api.js');
const { planningPage } = await import('../web/planning_page.js');
const criteria = [{ id: 'coverage', description: 'Sources supported', kind: 'manual', rubric: 'All answers have sources', minimum_score: 3 }];
const contract = { case_id: 'case', goal: '<img src=x onerror=alert(1)>', initial_state_sha256: 'a'.repeat(64),
  inputs: [{ id: 'source' }], artifacts: [{ id: 'report', format: 'json' }], criteria,
  units: [{ id: 'source', weight_key: '__proto__', operations: ['read'] }], scopes: [] };
let records = [
  { id: 'contract', kind: 'contract', document: contract },
  ...['left', 'right'].map(id => ({ id, kind: 'candidate', document: { contract_id: 'contract', title: id, steps: 'Calculate and cite', grants: [] } })),
  ...['left', 'right'].map(id => ({ id: 'review-' + id, kind: 'review', document: { candidate_id: id, feasible: true } })),
  { id: 'weights', kind: 'weights', document: { calibration_status: 'draft' } },
];
const calls = [], errors = [];
apiClient.get = async path => ({ ok: true, data: { items: path === '/planning/tasks' ? [{ task_id: 'task', goal: 'Task' }] : records } });
apiClient.post = async (path, body) => {
  calls.push({ path, body });
  if (path.endsWith('/compare')) return { ok: true, data: { frontier: ['left', 'right'], preferred: ['left'],
    calibration_status: 'draft', scores: { left: { cost: 12 } }, contract_equivalent_candidates: [] } };
  if (path.endsWith('/runs')) records.push({ id: 'run', kind: 'run', document: { contract_id: 'contract', candidate_id: 'left', verification: { status: 'needs_review' } } });
  return { ok: true, data: { id: 'new' } };
};
const all = (node = root) => [node, ...node.children.flatMap(child => all(child))];
const text = () => all().map(node => node.textContent).join('\n');
const box = title => all().find(node => node.tagName === 'details' && node.children[0]?.textContent === title);
const form = title => box(title).children.find(node => node.tagName === 'form');
const input = (parent, title) => all(parent).find(node => node.tagName === 'label' && node.textContent.startsWith(title)).children[0];
const file = content => { const bytes = Buffer.from(content); return { size: bytes.length, text: async () => content, arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) }; };
const panel = planningPage(error => errors.push(error));
await panel.open(true);
assert(text().includes(contract.goal)); // rendered as textContent, never innerHTML
const weightForm = form('建立权重版本');
assert.equal(input(weightForm, '__proto__').value, '');
input(weightForm, '__proto__').value = '2';
input(weightForm, '定权依据').value = 'Independent calibration rationale';
await weightForm.fire('submit');
assert.equal(calls.at(-1).body.weights.__proto__.read, 2);
await form('比较权限暴露').fire('submit');
assert(text().includes('预计权限暴露成本 12'));
assert(text().includes('成果等价性待两条路径分别执行'));
assert.equal(calls.at(-1).body.contract_id, 'contract');
const imported = form('导入 CodeArts 候选路径');
input(imported, '由 CodeArts').files = [file('{"contract_id":"forged","title":"new candidate"}')];
await imported.fire('submit');
assert.equal(calls.at(-1).body.contract_id, 'contract');
const runForm = form('上传本次执行的输入与交付物');
input(runForm, '本次执行初始状态').value = 'a'.repeat(64);
input(runForm, '实际输入').files = [file('source content')];
input(runForm, '实际成果').files = [file('{"total":12.5}')];
await runForm.fire('submit');
assert.equal(Buffer.from(calls.at(-1).body.artifacts[0].content_base64, 'base64').toString(), '{"total":12.5}');
const acceptance = form('人工验收');
const before = calls.length;
await acceptance.fire('submit');
assert.equal(calls.length, before);
assert(errors.at(-1).includes('请核实执行来源'));
for (const node of all(acceptance).filter(node => node.type === 'checkbox')) node.checked = true;
input(acceptance, 'Sources supported').value = 4;
input(acceptance, '验收依据').value = 'Checked original evidence';
await acceptance.fire('submit');
assert.equal(calls.at(-1).body.scores.coverage, 4);
assert.equal(calls.at(-1).body.attest_input_execution, true);

// A response for an abandoned member/task must never repopulate the new view.
let release;
apiClient.get = async path => path === '/planning/tasks'
  ? { ok: true, data: { items: [{ task_id: 'task', goal: 'Task' }] } }
  : new Promise(resolve => { release = resolve; });
const loading = panel.open(true);
while (!release) await Promise.resolve();
panel.reset();
release({ ok: true, data: { items: records } });
await loading;
assert.equal(root.children.length, 0);
await panel.open(false);
assert(text().includes('请使用管理凭证'));
// Verification renders untrusted evidence as text and exposes only the assigned owner's decision.
const { renderVerification } = await import('../web/verification_panel.js');
const verificationRoot = new Element('section'); root.append(verificationRoot);
const verification = { policy: { max_supplements: 2, max_model_calls: 1, semantic_question: 'Grounded?',
  escalation_owners: ['owner'], requirements: [], human_questions: [] },
  state: { supplements: 1, model_calls: 0, facts: {}, claim: '<img src=x onerror=alert(1)> actual artifact' },
  decision: { action: 'model', reason: '<script>untrusted</script>' } };
apiClient.get = async () => ({ ok: true, data: verification });
apiClient.post = async (path, body) => {
  calls.push({ path, body });
  verification.state.model_calls = 1;
  verification.decision = { action: 'human', reason: 'Unresolved source attribution' };
  return { ok: true, data: verification };
};
await renderVerification(verificationRoot, 'task', 'case', message => errors.push(message), 'owner');
assert(text().includes('<script>untrusted</script>'));
assert(text().includes('<img src=x onerror=alert(1)> actual artifact'));
await all(verificationRoot).find(node => node.textContent === '调用独立语义验证器').fire('click');
assert(calls.at(-1).path.endsWith('/model'));
const decisionForm = all(verificationRoot).find(node => node.tagName === 'form');
input(decisionForm, '决定依据').value = 'Checked original sources';
input(decisionForm, '我已核对当前成果').checked = true;
await decisionForm.fire('submit');
assert.equal(calls.at(-1).body.question_id, '__review__');
await renderVerification(verificationRoot, 'task', 'case', () => {}, 'other');
assert(!all(verificationRoot).some(node => node.tagName === 'form'));
verification.decision = { action: 'blocked', forbidden: ['source'], reason: 'Read permission must be corrected' };
await renderVerification(verificationRoot, 'task', 'case', () => {}, 'owner');
assert(all(verificationRoot).some(node => node.textContent === '向事实来源补证／重新核对'));
verification.decision = { action: 'blocked', reason: 'Owner rejected this artifact' };
await renderVerification(verificationRoot, 'task', 'case', () => {}, 'owner');
assert(!all(verificationRoot).some(node => node.textContent === '向事实来源补证／重新核对'));
verification.decision = { action: 'configure', reason: 'Expected terminal states required' };
verification.policy.requirements = [{ id: 'operation', source: 'operation', operation_id: 'write-1', question: 'Did it succeed?' }];
await renderVerification(verificationRoot, 'task', 'case', () => {}, 'owner');
assert(text().includes('等待任务负责人配置可接受终态'));
assert(!all(verificationRoot).some(node => node.textContent === '向事实来源补证／重新核对'));
verification.policy.requirements[0].expected_states = ['success'];
verification.decision = { action: 'revise', reason: 'Actual failure does not meet required success' };
await renderVerification(verificationRoot, 'task', 'case', () => {}, 'owner');
assert(text().includes('可接受终态：success'));
assert(!all(verificationRoot).some(node => node.tagName === 'form'));
console.log('PLANNING_PAGE_WORKFLOW_PASS');
