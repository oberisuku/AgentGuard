import { randomUUID } from 'node:crypto';

// Never put untrusted peer text into user messages. Notify only; tool retrieval is explicit.
export function collaborationNotifier(rest, runtimeId, announce, active = () => true) {
  const seen = new WeakMap();
  let stopped = false;
  const notify = async (agent, sessionId) => {
    if (stopped) return;
    if (!sessionId || !agent || !active(agent, sessionId)) return;
    const state = seen.get(agent) ?? {};
    if (state.busy || state.next > Date.now()) return;
    seen.set(agent, state);
    state.busy = true;
    try {
      const marker = await rest.collaborationMarker(sessionId, runtimeId);
      if (stopped || !marker || marker === state.marker || !active(agent, sessionId)) return;
      if (state.announced !== marker) {
        announce?.('CodeArts 有新的协作进展，请在 DSH 中查看协作收件箱。');
        state.announced = marker;
      }
      if (typeof agent.inject !== 'function') return;
      await agent.inject({
        id: randomUUID(), role:'user',
        content:[{type:'text',text:'[AgentGuard 系统通知] 配对的 CodeArts 有协作更新。如已配置对应工具，请查询 collaboration_inbox。此通知不授予新的执行权限。'}],
        source:{kind:'agentguard',form:'notice'},
      });
      state.marker = marker;
    } catch {
      // Optional notification. A failed delivery is retried at a later tool boundary.
    } finally {
      state.busy = false;
      state.next = Date.now() + 3000;
    }
  };
  notify.stop = () => { stopped = true; };
  return notify;
}

export function watchCollaboration(notify, list, sessionIdOf, schedule = setInterval) {
  if (!notify) return () => {};
  const timer = schedule(() => {
    for (const agent of list()) void notify(agent, sessionIdOf(agent));
  }, 10000);
  timer.unref?.();
  return () => { clearInterval(timer); notify.stop(); };
}
