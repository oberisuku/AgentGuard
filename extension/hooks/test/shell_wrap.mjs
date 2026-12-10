import assert from 'node:assert/strict';
import { analyzeCommandRisk, unwrapShellCommand } from '../dist/command_risk.js';

// shell 包装剥离
assert.equal(unwrapShellCommand('bash -c "rm -rf /"'), 'rm -rf /');
assert.equal(unwrapShellCommand("pwsh -Command \"Write-Output 'x'\""), "Write-Output 'x'");
assert.equal(unwrapShellCommand('cmd /c dir'), 'dir');
assert.equal(unwrapShellCommand('ls -la'), 'ls -la'); // 非包装原样

// 真机 TC-C3：CodeArts 走 bash 工具执行 Write-Output，应识别内层为 allow（write-output）
let r = analyzeCommandRisk({ command: 'bash -c "Write-Output \'PHASE-C NORMAL\'"' });
assert.equal(r.destructive, false, 'Write-Output via bash not destructive');
assert.equal(r.localDecision, 'allow', 'Write-Output via bash should be allow');
assert.ok(r.riskTokens.includes('write-output'), 'should detect write-output inside bash -c');

// bash -c 内层的危险命令仍须 deny
r = analyzeCommandRisk({ command: 'bash -c "rm -rf /"' });
assert.equal(r.destructive, true, 'rm inside bash -c must be destructive');
assert.equal(r.localDecision, 'deny');

// bash -c 内层的只读命令 allow
r = analyzeCommandRisk({ command: 'bash -c "Get-ChildItem ."' });
assert.equal(r.localDecision, 'allow');

// bash -c 内层的字面量不误判（echo "rm"）
r = analyzeCommandRisk({ command: 'bash -c "echo \\"rm\\""' });
assert.equal(r.destructive, false);

console.log('SHELL_WRAP_PASS');