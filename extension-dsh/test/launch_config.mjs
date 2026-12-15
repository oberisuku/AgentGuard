import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, realpathSync, mkdirSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { normalizeConfig } from '../src/index.js';

delete process.env.AGENTGUARD_DSH_WS;
delete process.env.AGENTGUARD_DSH_PROFILE;
delete process.env.AGENTGUARD_DSH_TASK;
const installed = { hubUrl: 'ws://127.0.0.1:8080/ws/agent', taskId: '' };
assert.equal(normalizeConfig(installed).hubUrl, installed.hubUrl);
assert.equal(normalizeConfig(installed).taskId, '');

process.env.AGENTGUARD_DSH_WS = 'ws://127.0.0.1:18085/ws/agent';
process.env.AGENTGUARD_DSH_TASK = 'dsh-coop';
process.env.AGENTGUARD_WORKSPACE = 'fixture-workspace';
const coop = normalizeConfig(installed);
assert.equal(coop.hubUrl, 'ws://127.0.0.1:18085/ws/agent');
assert.equal(coop.taskId, 'dsh-coop');
assert.equal(coop.workspaceRoot, 'fixture-workspace');
const previousProject = {...installed, workspaceRoot:'old-workspace'};
assert.equal(normalizeConfig(previousProject).workspaceRoot,'old-workspace');
const scratch=mkdtempSync(join(tmpdir(),'ag-profile-'));
const homeKey=process.platform==='win32'?'USERPROFILE':'HOME';
const saved=process.env[homeKey];
process.env[homeKey]=realpathSync.native(scratch);
const root=join(process.env[homeKey],'协同开发测试');
mkdirSync(root);
const key=createHash('sha256').update(process.platform==='win32'?root.toLowerCase():root).digest('hex').slice(0,20);
const base=join(process.env[homeKey],'.agentguard','projects',key);
mkdirSync(base,{recursive:true});
const profile=join(base,'profile.json');
process.env.AGENTGUARD_WORKSPACE=root;
try {
  writeFileSync(profile,JSON.stringify({origin:'http://127.0.0.1:18085',token:'test-fixture'}));
  process.env.AGENTGUARD_DSH_PROFILE=profile;
  process.env.AGENTGUARD_HTTP='http://127.0.0.1:18085';
  assert.equal(normalizeConfig(installed).token,'test-fixture');
  assert.equal(normalizeConfig(previousProject).workspaceRoot,root);
  delete process.env.AGENTGUARD_WORKSPACE;
  assert.throws(()=>normalizeConfig(previousProject),/缺少项目/);
  process.env.AGENTGUARD_WORKSPACE=scratch;
  assert.throws(()=>normalizeConfig(previousProject),/不匹配/);
  process.env.AGENTGUARD_WORKSPACE=root;
  process.env.AGENTGUARD_HTTP='http://localhost:8080';
  assert.throws(()=>normalizeConfig(installed),TypeError);
} finally {
  delete process.env.AGENTGUARD_DSH_PROFILE;
  delete process.env.AGENTGUARD_HTTP;
  if (saved) process.env[homeKey]=saved; else delete process.env[homeKey];
  rmSync(scratch,{recursive:true});
}
process.env.AGENTGUARD_DSH_WS = 'http://127.0.0.1:18085';
assert.throws(() => normalizeConfig(installed), /hubUrl/);
console.log('DSH_LAUNCH_CONFIG_PASS');

import {commandPurpose} from '../src/hooks/intercept.js';
assert.equal(commandPurpose({command:'node login-demo/test_frontend.mjs'}),'test');
assert.equal(commandPurpose({command:'node login-demo/test_frontend.mjs && echo next'}),'unknown');
assert.equal(commandPurpose({command:'python other.py'}),'unknown');
