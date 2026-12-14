// The public example is entirely local. Only the workbench submits files to the Hub.
const initial = { a: 100, b: 200 };
const items = [
  ['salesA', '产品 A', ['a'], x => x.a + 20],
  ['salesB', '产品 B', ['b'], x => x.b + 30],
  ['sales', '销售合计', ['salesA', 'salesB'], x => x.salesA + x.salesB],
  ['orderA', '产品 A', ['salesA'], x => Math.max(0, x.salesA - 40)],
  ['orderB', '产品 B', ['salesB'], x => Math.max(0, x.salesB - 80)],
  ['order', '补货合计', ['orderA', 'orderB'], x => x.orderA + x.orderB]
];

function fullCheck({ a, b }) {
  const salesA = 20 + a, salesB = 30 + b;
  const orderA = a > 20 ? a - 20 : 0, orderB = b > 50 ? b - 50 : 0;
  return { a, b, salesA, salesB, sales: a + b + 50, orderA, orderB, order: orderA + orderB };
}

export function recoverSales(previous, inputs, preview = false) {
  const values = { ...previous, ...inputs }, states = {};
  const changed = new Set(['a', 'b'].filter(key => inputs[key] !== previous[key]));
  for (const [key, , parents, calculate] of items) {
    if (!parents.some(p => changed.has(p))) {
      states[key] = 'reused';
      continue;
    }
    if (parents.some(p => values[p] == null)) {
      values[key] = null;
      states[key] = 'missing';
    } else if (preview) {
      states[key] = 'computed';
      changed.add(key);
      continue;
    } else {
      values[key] = calculate(values);
      states[key] = 'computed';
    }
    if (previous[key] !== values[key]) changed.add(key);
  }
  return { values, states };
}

export function setupRecovery() {
  const get = key => document.getElementById('flow-' + key);
  const a = get('a'), b = get('b'), action = get('action');
  const labels = { reused: '沿用', missing: '缺数据', computed: '已重算' };
  let accepted = fullCheck(initial), version = 1, phase = 'initial', draft;

  function read(input) {
    return /^\d{1,5}$/.test(input.value.trim()) ? Number(input.value) : null;
  }
  function current() {
    return { a: read(a), b: read(b) };
  }
  function edit() {
    const inputs = current();
    phase = inputs.a == null || inputs.b == null ? 'missing' :
      inputs.a === accepted.a && inputs.b === accepted.b ? 'initial' : 'changed';
    draft = recoverSales(accepted, inputs, true);
    render();
  }
  function render() {
    const ready = phase === 'ready', done = phase === 'done', start = phase === 'initial';
    const before = done ? draft.before : accepted;
    const count = Object.values(draft.states).filter(x => x === 'computed').length;
    get('version').textContent = '第 ' + version + ' 版' + (ready ? ' → 待复核' : done ? ' · 已确认' : '');
    get('new').textContent = done ? '确认后' : ready ? '重算后' : '当前';
    const status = {
      initial: '修改任一销量，查看月报和补货单的变化。',
      missing: '请填入 0 至 99999 的整数。缺少销量时暂停确认。',
      changed: count + ' 项可能受影响，' + (items.length - count) + ' 项可沿用。',
      ready: '补货合计 ' + before.order + ' → ' + draft.values.order + ' 件，请复核新版本。',
      done: '已复核全部 6 项，重算 ' + count + ' 项，沿用 ' + (items.length - count) + ' 项。'
    };
    get('status').textContent = status[phase];
    action.textContent = start ? '模拟销量变化' : ready ? '复核并确认' : done ? '下载新版本' : '局部重算';
    action.disabled = phase === 'missing';
    for (const [key] of items) {
      const state = draft.states[key], pending = state === 'computed' && !ready && !done;
      const row = get(key);
      row.dataset.state = start ? 'initial' : pending ? 'pending' : state;
      row.children[1].textContent = before[key];
      row.children[2].textContent = pending ? '…' : draft.values[key] ?? '—';
      row.children[3].textContent = start ? '已核对' : pending ? '待重算' : labels[state];
    }
    for (const field of [a, b]) field.setAttribute('aria-invalid', String(read(field) == null));
  }
  for (const [key, title] of items) {
    const row = document.createElement('div');
    row.id = 'flow-' + key;
    row.className = 'flow-row';
    for (const text of [title, '', '', '']) {
      const cell = document.createElement('span');
      cell.textContent = text;
      row.append(cell);
    }
    get(key.startsWith('sales') ? 'report' : 'plan').append(row);
  }
  a.oninput = b.oninput = edit;
  get('reset').onclick = () => {
    version = 1;
    accepted = fullCheck(initial);
    a.value = initial.a;
    b.value = initial.b;
    edit();
  };
  action.onclick = () => {
    const inputs = current();
    if (inputs.a !== draft.values.a || inputs.b !== draft.values.b) return edit();
    if (phase === 'initial') {
      a.value = accepted.a === 150 ? 100 : 150;
      return edit();
    }
    if (phase === 'changed') {
      draft = recoverSales(accepted, inputs);
      phase = 'ready';
    } else if (phase === 'ready') {
      const expected = fullCheck(inputs);
      if (!items.every(([key]) => expected[key] === draft.values[key])) {
        get('status').textContent = '复核结果不一致，请重置后重试。';
        return;
      }
      draft.before = accepted;
      accepted = draft.values;
      version++;
      phase = 'done';
    } else if (phase === 'done') {
      const link = document.createElement('a');
      const report = { example: true, version, previous: draft.before, current: accepted, checks: draft.states };
      link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
      link.download = '销售月报与补货单-v' + version + '.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
    render();
  };
  edit();
}
