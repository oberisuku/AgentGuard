interface PathContext {
  client_os: 'windows' | 'posix';
  workspace_root: string;
  host: string;
}

export class RestClient {
  constructor(private opts: { baseUrl: string; token: string }) {}

  private async post(path: string, body: object): Promise<Record<string, unknown>> {
    const response = await fetch(this.opts.baseUrl + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-AgentGuard-Token': this.opts.token },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error(`AgentGuard ${path} 返回 HTTP ${response.status}`);
    return await response.json() as Record<string, unknown>;
  }

  async bindSession(sessionId: string, taskId: string, context: PathContext): Promise<void> {
    const result = await this.post(`/sessions/${encodeURIComponent(sessionId)}/bind`, {
      task_id: taskId, ...context,
    });
    if (result.ok !== true) throw new Error(`AgentGuard 会话绑定失败（task=${taskId}）`);
  }

  async createAuthorization(taskId: string, req: PathContext & {
    path: string; sessionId: string; operation: 'read' | 'write'; reason: string;
  }): Promise<number> {
    const { sessionId, ...fields } = req;
    const result = await this.post(`/tasks/${encodeURIComponent(taskId)}/authorize`, {
      ...fields, session_id: sessionId, source: 'agent_suggestion',
    });
    if (typeof result.auth_id !== 'number') throw new Error('AgentGuard 授权响应缺少 auth_id');
    return result.auth_id;
  }
}
