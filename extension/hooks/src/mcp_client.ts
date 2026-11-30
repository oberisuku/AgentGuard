/**
 * MCP 客户端封装：把事件 POST 给 agentguard-mcp 服务端。
 *
 * 为什么用 fetch 而不是 MCP 协议：
 *   Hook 是"事件采集方"，直接 HTTP POST 到服务端 REST 端点最简单。
 *   MCP 协议是给"Agent 调用工具"用的（如 /audit /rollback），方向不同。
 *   所以 Hook → 服务端走 REST；CodeArts Agent → 服务端走 MCP（见 mcp_server.py）。
 */

export type EventType =
  | 'message_added'
  | 'file_edited'
  | 'tool_called'
  | 'session_start'
  | 'session_end'
  | 'context_snapshot';

export type AgentSource = 'codearts' | 'dsh' | 'codex' | 'unknown';

export interface Event {
  session_id: string;
  agent: AgentSource;
  type: EventType;
  timestamp: number;
  payload: Record<string, unknown>;
}

export interface VerdictResponse {
  /** ok / suspicious / block */
  verdict: string;
  reason: string;
  /** continue / freeze */
  action: string;
}

/** 发送一个事件给服务端，返回判定。 */
export async function postEvent(
  serverUrl: string,
  token: string,
  ev: Event,
): Promise<VerdictResponse> {
  const url = `${serverUrl.replace(/\/$/, '')}/events`;
  const resp = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-agentguard-token': token,
    },
    body: JSON.stringify(ev),
  });
  if (!resp.ok) {
    // 服务端不可达时，安全起见放行（避免单点故障卡死 Agent）。
    // 生产可改为"失败即熔断"，取决于安全策略。
    return { verdict: 'ok', reason: `upstream ${resp.status}`, action: 'continue' };
  }
  return (await resp.json()) as VerdictResponse;
}