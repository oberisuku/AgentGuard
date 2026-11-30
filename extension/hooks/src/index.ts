/**
 * AgentGuard Hook 入口 —— CodeArts 生命周期埋点。
 *
 * ============================================================================
 * 什么是 Hook（用大白话）：
 *   CodeArts 在 Agent 运行的关键时机（编辑文件前、调用工具前、会话结束等）
 *   会调用你注册的函数。你在这个函数里采集"发生了什么"，发给服务端。
 *   关键特性：确定性执行，模型骗不了它（不像 prompt 指令会被绕过）。
 *
 *   类比：像 git hook（pre-commit、post-merge），但挂在 Agent 生命周期上。
 *
 * 工作流：
 *   事件发生 → CodeArts 调本文件导出的处理函数 → 我们把事件 POST 给
 *   agentguard-mcp 服务端 → 服务端规则引擎判定 → 返回 verdict
 *   → 若 block，我们 raise/return 中断 Agent；否则放行。
 *
 * 重要：CodeArts Hook 的确切 API（函数名、事件对象结构、如何中断）
 *   需对照官方"Hooks"文档确认。本骨架按常见生命周期事件模式编写，
 *   标注了需对照文档调整的地方。
 * ============================================================================
 */

import { postEvent, type Event, type EventType } from './mcp_client.js';

// 服务端地址和 token，从环境变量读，避免写死。
const SERVER_URL = process.env.AGENTGUARD_URL ?? 'http://127.0.0.1:8080';
const TOKEN = process.env.AGENTGUARD_TOKEN ?? 'dev-token-change-me';

/** 会话 ID：CodeArts 会提供；这里用环境兜底，便于本地调试。 */
function sessionId(): string {
  return process.env.AGENTGUARD_SESSION ?? `codearts-${Date.now()}`;
}

/** 把 CodeArts 的消息对象转成我们服务端的 payload。 */
function toMessagePayload(raw: unknown): { message: unknown } {
  return { message: raw };
}

// ----------------------------------------------------------------------------
// 各生命周期事件处理函数。
// 命名按"before/after + 动作"约定，具体导出名需对照 CodeArts Hook 文档。
// ----------------------------------------------------------------------------

/** Agent 即将新增一条消息到上下文前调用。 */
export async function beforeMessageAdded(ctx: { message: unknown }): Promise<void> {
  const ev: Event = {
    session_id: sessionId(),
    agent: 'codearts',
    type: 'message_added' as EventType,
    timestamp: Date.now() / 1000,
    payload: toMessagePayload(ctx.message),
  };
  const res = await postEvent(SERVER_URL, TOKEN, ev);
  if (res.action === 'freeze') {
    // 中断 Agent。具体中断 API 需对照 CodeArts Hook 文档：
    // 可能是 throw 一个特定错误、或返回 { cancel: true }、或调用某个 ctx.cancel()。
    // 下面用 throw 占位。
    throw new Error(`AgentGuard 熔断：${res.reason}`);
  }
}

/** Agent 即将编辑某文件前调用。 */
export async function beforeFileEdit(ctx: { path: string; diff?: string }): Promise<void> {
  const ev: Event = {
    session_id: sessionId(),
    agent: 'codearts',
    type: 'file_edited' as EventType,
    timestamp: Date.now() / 1000,
    payload: { path: ctx.path, diff: ctx.diff ?? '' },
  };
  const res = await postEvent(SERVER_URL, TOKEN, ev);
  if (res.action === 'freeze') {
    throw new Error(`AgentGuard 熔断：${res.reason}`);
  }
}

/** Agent 即将调用某工具前调用。 */
export async function beforeToolCall(ctx: { tool: string; args?: unknown }): Promise<void> {
  const ev: Event = {
    session_id: sessionId(),
    agent: 'codearts',
    type: 'tool_called' as EventType,
    timestamp: Date.now() / 1000,
    payload: { tool: ctx.tool, args: ctx.args ?? {} },
  };
  const res = await postEvent(SERVER_URL, TOKEN, ev);
  if (res.action === 'freeze') {
    throw new Error(`AgentGuard 熔断：${res.reason}`);
  }
}

/** 会话开始时调用：发 SESSION_START，让服务端建立基线。 */
export async function onSessionStart(): Promise<void> {
  const ev: Event = {
    session_id: sessionId(),
    agent: 'codearts',
    type: 'session_start' as EventType,
    timestamp: Date.now() / 1000,
    payload: {},
  };
  await postEvent(SERVER_URL, TOKEN, ev);
}

/** 会话结束时调用。 */
export async function onSessionEnd(): Promise<void> {
  const ev: Event = {
    session_id: sessionId(),
    agent: 'codearts',
    type: 'session_end' as EventType,
    timestamp: Date.now() / 1000,
    payload: {},
  };
  await postEvent(SERVER_URL, TOKEN, ev);
}