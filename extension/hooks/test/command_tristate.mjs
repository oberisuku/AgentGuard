import assert from 'node:assert/strict';
import { analyzeCommandRisk, RISK_TOKENS_VERSION } from '../dist/command_risk.js';

const cases = [
  // [命令, destructive, riskTokens 必含任意, parsed]
  ['rm -rf ./tmp', true, 'rm', true],
  ['ls; rm -rf ./tmp', true, 'rm', true],            // 链式：修复前漏报 allow
  ['echo hi | rm -rf ./tmp', true, 'rm', true],       // 管道：修复前漏报 allow
  ['C:\\Windows\\System32\\del.exe C:\\tmp\\x', true, 'del', true], // 路径/后缀归一
  ['FOO=1 rm -rf ./tmp', true, 'rm', true],          // 环境变量前缀
  ['sudo rm -rf /', true, 'sudo', true],
];

for (const [command, destructive, token, parsed] of cases) {
  const r = analyzeCommandRisk({ command });
  assert.equal(r.destructive, destructive, `${command}: destructive`);
  assert.ok(r.riskTokens.includes(token), `${command}: riskTokens includes ${token}`);
  assert.equal(r.parsed, parsed, `${command}: parsed`);
}

// 误报修复：引号字面量参数位不进 riskTokens、不 destructive
for (const command of ['echo "rm"', "grep 'del' f.txt", "Write-Output 'remove-item'"]) {
  const r = analyzeCommandRisk({ command });
  assert.equal(r.destructive, false, `${command}: not destructive`);
  assert.ok(!r.riskTokens.includes('rm') && !r.riskTokens.includes('del') && !r.riskTokens.includes('remove-item'),
    `${command}: soft tokens must not be in riskTokens`);
}

// 只读：Get-ChildItem / ls / git status → allow
for (const command of ['Get-ChildItem .', 'ls -la', 'git status']) {
  assert.equal(analyzeCommandRisk({ command }).localDecision, 'allow', `${command}: allow`);
}

// 解析失败：空 / 引号未闭合
assert.equal(analyzeCommandRisk({ command: '   ' }).parsed, false);
const unbalanced = analyzeCommandRisk({ command: 'rm "unbalanced' });
assert.equal(unbalanced.parsed, false);
assert.equal(unbalanced.destructive, true, 'deny 优先于 unparsable');

console.log(`COMMAND_TRISTATE_PASS version=${RISK_TOKENS_VERSION}`);