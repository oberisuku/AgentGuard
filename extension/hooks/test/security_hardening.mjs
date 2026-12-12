/**
 * 安全加固上报纯逻辑断言（用编译产物，不引入 npm 依赖）。
 * 覆盖 T15 序号语义 / T16 正文声明 / T21 三段 operation_id / T22 写前快照与回滚指令解析。
 */
import assert from 'node:assert';

import {
  MessageSequencer,
  buildMessagePayload,
  computeOperationId,
  buildToolResultPayload,
  buildWriteSnapshot,
  parseRollbackInstruction,
  decideRollback,
  contentDigestOfBytes,
  normalizeDigest,
  digestOf,
} from '../dist/security_hardening.js';

// 1. 消息追加序号：仅消息自增，可从服务端续接，不回退
const seq = new MessageSequencer();
assert.equal(seq.next(), 1);
assert.equal(seq.next(), 2);
seq.reseed(5);
assert.equal(seq.next(), 6);
seq.reseed(3); // 不允许回退
assert.equal(seq.next(), 7);
assert.equal(new MessageSequencer(10).next(), 11);

// 2. 消息体：正文 on/off 声明 + 序号语义 + 摘要始终提供
const on = buildMessagePayload({ role: 'user', content: 'hello', timestamp: 1, sequence: 1, reportBody: true });
assert.equal(on.report_body, 'on');
assert.equal(on.sequence, 1);
assert.equal(on.sequence_semantics, 'message_append');
assert.equal(on.message.content, 'hello');
assert.equal(on.content_digest, digestOf('hello'));
const off = buildMessagePayload({ role: 'user', content: 'secret', timestamp: 1, sequence: 2, reportBody: false });
assert.equal(off.report_body, 'off');
assert.equal(off.message.content, '');
assert.equal(off.content_digest, digestOf('secret'));

// 3. operation_id：call_id 优先，否则派生稳定值
assert.equal(computeOperationId({ callId: 'call-1', sessionId: 's', tool: 'write' }), 'call-1');
const a = computeOperationId({ sessionId: 's', tool: 'write', argsDigest: 'd' });
const b = computeOperationId({ sessionId: 's', tool: 'write', argsDigest: 'd' });
assert.equal(a, b);
assert.match(a, /^op_/);

// 4. 执行结果段：成功/失败如实，不伪造成功
assert.equal(buildToolResultPayload({ tool: 'write', operationId: 'o', ok: true }).state, 'success');
const failed = buildToolResultPayload({ tool: 'write', operationId: 'o', ok: false, error: 'boom' });
assert.equal(failed.state, 'fail');
assert.equal(failed.error, 'boom');

// 5. 写前快照：带 write_intent 与内容摘要
const snap = buildWriteSnapshot({ sessionId: 's', operationId: 'o', path: '/x', content: 'old', existed: true });
assert.equal(snap.write_intent, true);
assert.equal(snap.content_digest, digestOf('old'));
assert.equal(snap.existed, true);
assert.equal(snap.path, '/x');

// 6. 回滚指令解析：缺字段一律拒绝，完整字段正常解析
assert.equal(parseRollbackInstruction(null), null);
assert.equal(parseRollbackInstruction({ path: '/x' }), null); // 缺 content
assert.equal(parseRollbackInstruction({ content: 'x' }), null); // 缺 path
assert.deepEqual(
  parseRollbackInstruction({ operation_id: 'o', path: '/x', content: 'old', content_digest: 'd' }),
  { operationId: 'o', path: '/x', content: 'old', contentDigest: 'd' },
);

// 7. 回滚决策（T22）：拒绝类 + 正常写回 + 幂等 + 移除
const oldBytes = Buffer.from('old-content', 'utf8');
const oldDigest = contentDigestOfBytes(oldBytes);
const otherDigest = contentDigestOfBytes(Buffer.from('new-content', 'utf8'));
// 缺触发主体 → 拒绝
assert.equal(decideRollback({ content: 'x' }, null, true).errorCode, 'E_ROLLBACK_NO_TRIGGER');
// 路径非法/越界 → 拒绝
assert.equal(decideRollback({ triggered_by: 'admin', content: 'x' }, null, false).errorCode, 'E_ROLLBACK_BAD_PATH');
// 冲突：当前摘要与 expect 不符
assert.equal(
  decideRollback({ triggered_by: 'admin', content: 'x', expect_current_digest: otherDigest }, oldDigest, true).result,
  'conflict',
);
assert.equal(
  decideRollback({ triggered_by: 'admin', content: 'x', expect_current_digest: otherDigest }, null, true).result,
  'conflict',
);
// 缺内容 → 拒绝
assert.equal(decideRollback({ triggered_by: 'admin' }, null, true).errorCode, 'E_ROLLBACK_BAD_BODY');
// 摘要不自洽 → 拒绝
assert.equal(
  decideRollback({ triggered_by: 'admin', content: 'x', content_digest: oldDigest }, null, true).errorCode,
  'E_ROLLBACK_DIGEST_MISMATCH',
);
// 正常写回
const normal = decideRollback({ triggered_by: 'admin', content: 'old-content' }, otherDigest, true);
assert.equal(normal.ok, true);
assert.equal(normal.action, 'write');
assert.equal(normal.noop, undefined);
assert.equal(normal.contentDigest, oldDigest);
assert.ok(Buffer.isBuffer(normal.contentBuf));
// 幂等：当前已等于恢复内容 → 不重复写
const idem = decideRollback({ triggered_by: 'admin', content: 'old-content' }, oldDigest, true);
assert.equal(idem.ok, true);
assert.equal(idem.noop, true);
// 移除：当前存在
const removeExisting = decideRollback({ triggered_by: 'admin', remove: true }, oldDigest, true);
assert.equal(removeExisting.action, 'remove');
assert.equal(removeExisting.noop, undefined);
// 移除幂等：当前不存在
const removeAbsent = decideRollback({ triggered_by: 'admin', remove: true }, null, true);
assert.equal(removeAbsent.noop, true);
assert.equal(removeAbsent.removed, true);
// 摘要规范化：合法带/不带前缀统一，非法返回 null
assert.equal(normalizeDigest('sha256:' + 'A'.repeat(64)), 'sha256:' + 'a'.repeat(64));
assert.equal(normalizeDigest('a'.repeat(64)), 'sha256:' + 'a'.repeat(64));
assert.equal(normalizeDigest('deadbeef'), null);
assert.equal(normalizeDigest(123), null);

console.log('SECURITY_HARDENING_PASS');
