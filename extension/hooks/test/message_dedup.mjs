/**
 * F-007 客户端消息去重矩阵（用编译产物断言，不引入 npm 依赖）。
 */
import assert from 'node:assert';

import { MessageDeduper, identityOf, messageIdOf } from '../dist/message_identity.js';

// 1. 同一身份只发一次
const deduper = new MessageDeduper(4);
const first = messageIdOf('user', 'hello', 1.0);
const second = messageIdOf('user', 'hello', 2.0);
assert.equal(deduper.shouldSend(first), true);
assert.equal(deduper.shouldSend(first), false);
// 同一内容不同时间戳视为不同消息
assert.equal(deduper.shouldSend(second), true);

// 2. LRU 上限：超过容量后最老的被淘汰，可再次发送
const small = new MessageDeduper(2);
assert.equal(small.shouldSend('a'), true);
assert.equal(small.shouldSend('b'), true);
assert.equal(small.shouldSend('c'), true);  // 淘汰 a
assert.equal(small.size, 2);
assert.equal(small.shouldSend('a'), true);  // a 已淘汰，重新放行

// 3. 宿主 id 优先；缺失时摘要稳定
assert.equal(identityOf({ id: 'host-id', role: 'user', content: 'x' }, 9), 'host-id');
assert.equal(
  identityOf({ role: 'user', content: 'x', timestamp: 1 }, 9),
  identityOf({ role: 'user', content: 'x', timestamp: 1 }, 9),
);

console.log('MESSAGE_DEDUP_PASS');