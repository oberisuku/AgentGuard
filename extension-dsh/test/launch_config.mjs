import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, unlinkSync, rmdirSync } from 'node:fs';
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
const profile=join(scratch,'profile.json');
try {
  writeFileSync(profile,JSON.stringify({origin:'http://127.0.0.1:18085',token:'test-fixture'}));
  process.env.AGENTGUARD_DSH_PROFILE=profile;
  process.env.AGENTGUARD_HTTP='http://127.0.0.1:18085';
  assert.equal(normalizeConfig(installed).token,'test-fixture');
  assert.equal(normalizeConfig(previousProject).workspaceRoot,'fixture-workspace');
  delete process.env.AGENTGUARD_WORKSPACE;
  assert.equal(normalizeConfig(previousProject).workspaceRoot,'old-workspace');
  process.env.AGENTGUARD_HTTP='http://localhost:8080';
  assert.throws(()=>normalizeConfig(installed),TypeError);
} finally {
  delete process.env.AGENTGUARD_DSH_PROFILE;
  delete process.env.AGENTGUARD_HTTP;
  unlinkSync(profile);
  rmdirSync(scratch);
}
process.env.AGENTGUARD_DSH_WS = 'http://127.0.0.1:18085';
assert.throws(() => normalizeConfig(installed), /hubUrl/);
console.log('DSH_LAUNCH_CONFIG_PASS');

import {commandPurpose} from '../src/hooks/intercept.js';
assert.equal(commandPurpose({command:'node login-demo/test_frontend.mjs'}),'test');
assert.equal(commandPurpose({command:'node login-demo/test_frontend.mjs && echo next'}),'unknown');
assert.equal(commandPurpose({command:'python other.py'}),'unknown');
