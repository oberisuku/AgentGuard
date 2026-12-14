// The Hub owns the two calculations, the comparison and both downloads.
export function setupLedger() {
  const get = key => document.getElementById('ledger-' + key);
  const endpoint = '/demo/recovery';
  const files = { sales: null, order: null };
  let version = '', generation = 0, supplement = false, pending = false;
  const controls = ['check', 'reset', 'sales', 'order', 'download', 'bundle'];

  function status(text, state = '') {
    get('status').textContent = text;
    get('status').dataset.state = state;
  }
  function busy(value) {
    pending = value;
    for (const key of controls) get(key).disabled = value;
    get('card').setAttribute('aria-busy', String(value));
  }
  function clear(message) {
    version = '';
    get('report').hidden = true;
    get('version').textContent = '待核对';
    get('offline').hidden = true;
    status(message);
  }
  function line(target, values, state = '') {
    const row = document.createElement('div');
    row.className = 'ledger-line';
    row.dataset.state = state;
    for (const value of values) {
      const cell = document.createElement('span');
      cell.textContent = value;
      row.append(cell);
    }
    get(target).append(row);
  }
  function show(data) {
    version = data.version;
    get('version').textContent = 'Hub · ' + version.slice(0, 10);
    get('version').title = version;
    get('totals').replaceChildren();
    get('quantities').replaceChildren();
    const differences = [];
    for (const item of data.rows) {
      line('totals', [item.product, item.previous, item.sales, item.sales_reused ? '沿用' : '重算'],
        item.sales_reused ? '' : 'changed');
      const delta = item.delta;
      line('quantities', [item.product, item.submitted, item.required, delta > 0 ? '+' + delta : delta],
        delta ? 'changed' : 'ok');
      if (delta) differences.push(item.product + (delta > 0 ? '少订 ' : '多订 ') + Math.abs(delta) + ' 件');
    }
    status(data.matches ? '两项数量均与当前销量、库存相符。' : differences.join('，') + '。请先更正补货单。',
      data.matches ? 'ok' : 'changed');
    const stock = data.rows.map(item => item.product + ' ' + item.stock).join('、');
    get('reason').textContent = data.channels + ' 个渠道 · 库存 ' + stock + ' 件。' +
      data.rows.map(item => item.product + (item.order_reused ? '沿用原计算' : '重新核算')).join('，') + '。';
    get('download').textContent = data.matches ? '下载补货单 ↓' : '下载修订单 ↓';
    get('report').hidden = false;
    get('check').textContent = files.sales || files.order || supplement ? '重新核对' : '载入门店补报';
  }

  async function request(url, options = {}) {
    let response;
    try {
      response = await fetch(url, { ...options, credentials: 'omit', redirect: 'error',
        cache: 'no-store', signal: AbortSignal.timeout(12000) });
    } catch {
      throw new Error('Hub 暂时无法连接，请重试。');
    }
    if (!response.ok) {
      const { detail } = await response.json().catch(() => ({}));
      const reason = typeof detail === 'string' ? detail : detail?.message;
      throw new Error([409, 413, 422].includes(response.status) && reason ? reason : 'Hub 核对服务不可用，请重试。');
    }
    return response;
  }
  async function encode(file) {
    if (!file.size || file.size > 8192) throw new Error('请选择非空且不超过 8 KiB 的 CSV。');
    let buffer;
    try { buffer = await file.arrayBuffer(); }
    catch { throw new Error('文件已变动，请重新选择。'); }
    return btoa(String.fromCharCode(...new Uint8Array(buffer)));
  }
  async function run(output = '') {
    if (pending || (output && !version)) return;
    const ticket = ++generation;
    busy(true);
    if (!output) clear('Hub 正在核对销量和补货单…');
    try {
      const sales = files.sales || await (await request(endpoint + '?file=' + (supplement ? 'supplement' : 'sales'))).blob();
      const body = { sales: await encode(sales) };
      if (files.order) body.order = await encode(files.order);
      const headers = { 'Content-Type': 'application/json' };
      if (output) headers['If-Match'] = '"' + version + '"';
      const response = await request(endpoint + (output ? '?export=' + output : ''), {
        method: 'POST', headers, body: JSON.stringify(body)
      });
      if (ticket !== generation) return;
      if (!output) return show(await response.json());
      const link = document.createElement('a');
      const bundle = output === 'bundle';
      if (!response.headers.get('Content-Type')?.startsWith(bundle ? 'application/zip' : 'text/csv')) {
        throw new Error('未收到对应文件，请重新核对。');
      }
      link.href = URL.createObjectURL(await response.blob());
      link.download = (bundle ? '核对包-' : '补货单-') + version.slice(0, 10) + (bundle ? '.zip' : '.csv');
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    } catch (error) {
      clear(error.message);
      get('status').dataset.state = 'changed';
      get('check').textContent = '重新核对';
      get('offline').hidden = false;
    } finally {
      busy(false);
    }
  }
  for (const key of Object.keys(files)) {
    get(key).onchange = () => {
      const file = get(key).files[0];
      if (!file) return;
      files[key] = file;
      get(key).value = '';
      get(key + '-name').textContent = file.name;
      if (key === 'sales') supplement = false;
      clear('文件已更换，请重新核对。');
      get('check').textContent = '提交核对';
    };
  }
  get('check').onclick = () => {
    if (!files.sales && !files.order && !supplement && version) {
      supplement = true;
      get('sales-name').textContent = '门店补报.csv';
    }
    run();
  };
  get('reset').onclick = () => {
    supplement = false;
    files.sales = files.order = null;
    get('sales-name').textContent = '渠道销量.csv';
    get('order-name').textContent = '补货原单.csv';
    run();
  };
  get('download').onclick = () => run('order');
  get('bundle').onclick = () => run('bundle');
  const observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) {
      observer.disconnect();
      if (!generation && !files.sales && !files.order) run();
    }
  });
  observer.observe(get('card'));
}
