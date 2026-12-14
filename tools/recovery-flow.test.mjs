import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const source = await readFile(new URL('../server/web/recovery_flow.js', import.meta.url));
const { recoverSales } = await import('data:text/javascript;base64,' + source.toString('base64'));
const first = Object.freeze({
  a: 100, b: 200, salesA: 120, salesB: 230, sales: 350, orderA: 80, orderB: 150, order: 230
});

test('a change to one product leaves the other product intact', () => {
  const next = recoverSales(first, { a: 150, b: 200 });
  assert.deepEqual(next.values, { ...first, a: 150, salesA: 170, sales: 400, orderA: 130, order: 280 });
  assert.deepEqual(Object.keys(next.states).filter(k => next.states[k] === 'reused'), ['salesB', 'orderB']);
});

test('unchanged replenishment stops propagation after a second edit', () => {
  const small = recoverSales(first, { a: 5, b: 200 });
  const next = recoverSales(small.values, { a: 15, b: 200 });
  assert.equal(next.values.sales, 265);
  assert.equal(next.values.order, 150);
  assert.equal(next.states.orderA, 'computed');
  assert.equal(next.states.order, 'reused');
});

test('missing input blocks only its dependent fields, and zero is valid', () => {
  const next = recoverSales(first, { a: null, b: 200 }, true);
  for (const key of ['salesA', 'sales', 'orderA', 'order']) {
    assert.equal(next.states[key], 'missing');
    assert.equal(next.values[key], null);
  }
  assert.equal(next.states.orderB, 'reused');
  assert.equal(recoverSales(first, { a: 0, b: 0 }).values.order, 0);
});
