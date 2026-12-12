/**
 * 操作标识（T21 / T22）：`operation_id` 的单一来源。
 *
 * 为什么单独抽一层：
 *   - 观测段（observability.js）与许可段（intercept.js）是两个**独立**的
 *     `tools/pre-execute` 监听器，但它们拿到的是**同一个 `exec` 对象**；
 *   - 有 `callId` 时直接用（与服务端既有 `call_id` 同值，便于审计回溯）；
 *   - 宿主没给 `callId` 时，必须给三段一个**稳定**的同一标识，绝不能各段各生成一个
 *     （否则服务端无法归并账本、回滚也无法定位）。
 *
 * 这里用 `WeakMap` 按 `exec` 对象缓存，天然做到"同一次工具调用 = 同一 operation_id"，
 * 不给宿主对象挂属性（不改宿主对象形状），也不会有内存泄漏（exec 释放即回收）。
 *
 * 另一项职责：**执行结果段只报一次**。拦截层在 deny/超时/拒绝时会如实上报
 * `state=not_executed`；若同一 `exec` 之后又收到 `tools/result`，不能改写成 success
 * （"不得伪造成功"）。用 `WeakSet` 记账即可。
 */

/** @type {WeakMap<object, string>} exec 对象 → operation_id */
const operationIds = new WeakMap();
/** @type {WeakSet<object>} 已上报过执行结果段的 exec */
const resultReported = new WeakSet();

let fallbackCounter = 0;

/**
 * 取（或分配）某次工具调用的 `operation_id`。
 *
 * - 有宿主 `callId` → 直接用它（与服务端既有 `call_id` 同值）；
 * - 否则 → `op-<时间基36>-<计数基36>`，同一 `exec` 恒定；
 * - 非对象（拿不到 exec）→ 返回 `null`，调用方不得编造。
 *
 * @param {unknown} exec DSH 的工具执行上下文
 * @returns {string|null}
 */
export function operationIdOf(exec) {
  if (!exec || typeof exec !== 'object') return null;
  const cached = operationIds.get(exec);
  if (cached) return cached;
  const raw = /** @type {any} */ (exec).callId ?? /** @type {any} */ (exec).callID;
  const callId = typeof raw === 'string' ? raw.trim() : '';
  fallbackCounter += 1;
  const id = callId || `op-${Date.now().toString(36)}-${fallbackCounter.toString(36)}`;
  operationIds.set(exec, id);
  return id;
}

/**
 * 登记"该 exec 的执行结果段已上报"。
 *
 * @param {unknown} exec
 * @returns {boolean} `true` = 本次是第一次（可以上报）；`false` = 已上报过（跳过）
 */
export function markResultReported(exec) {
  if (!exec || typeof exec !== 'object') return true;
  if (resultReported.has(exec)) return false;
  resultReported.add(exec);
  return true;
}

/** 是否已上报过执行结果段（只读查询，排障/测试用）。 */
export function isResultReported(exec) {
  return Boolean(exec && typeof exec === 'object' && resultReported.has(exec));
}

/** 执行结果段的 `state` 词表（契约 2.2.2-⑥，与服务端 `execution.state` 同义）。 */
export const EXEC_STATE = Object.freeze({
  SUCCESS: 'success',
  FAIL: 'fail',
  NOT_EXECUTED: 'not_executed',
});
