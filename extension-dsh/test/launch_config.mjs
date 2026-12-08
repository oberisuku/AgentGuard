import assert from 'node:assert/strict';
import { normalizeConfig } from '../src/index.js';

delete process.env.AGENTGUARD_DSH_WS;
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
process.env.AGENTGUARD_DSH_WS = 'http://127.0.0.1:18085';
assert.throws(() => normalizeConfig(installed), /hubUrl/);
console.log('DSH_LAUNCH_CONFIG_PASS');
