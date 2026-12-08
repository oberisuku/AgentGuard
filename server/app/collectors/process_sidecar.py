"""进程旁路采集器（L2 接入）：监控 dsh / codex 等外部桌面 Agent 的文件改动。

工作原理：
  1. 绑定目标进程 PID（psutil 校验存在）。
  2. 用 watchdog 监听工作目录的文件改动。
  3. 把事件 POST 给服务端 /events（带 x-agentguard-token 头，异步发送不阻塞事件循环）。

F-017 线程安全（2026-12-08）：
  - watchdog 回调在后台线程，**不能直接操作 asyncio.Queue**；
  - 只调用 `loop.call_soon_threadsafe(bridge.enqueue, ev)`，把真正的入队
    放到事件循环线程；
  - 队列满计数并写丢弃审计（首次、每 100 次），不宣称“绝不丢事件”；
  - `stop()` 先停 observer，再有界 flush（≤1s），最后写 session_end。
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.request

import psutil
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from ..config import settings
from ..models import AgentSource, Event, EventType

# /health 暴露的采集器指标（多实例时累加；不用于精确计费）。
collector_stats = {
    "collector_dropped": 0,
    "collector_queue_size": 0,
    "collector_running": False,
}


class _FileEventHandler(FileSystemEventHandler):
    """watchdog 事件处理器：只负责把事件“投递回事件循环线程”。

    `call_soon_threadsafe` 是跨线程唤醒事件循环的唯一安全入口；
    入队、计数、写审计都在 loop 线程内完成。
    """

    def __init__(self, session_id: str, agent: AgentSource, loop: asyncio.AbstractEventLoop,
                 enqueue):
        super().__init__()
        self.session_id = session_id
        self.agent = agent
        self._loop = loop
        self._enqueue = enqueue

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        ev = Event(
            session_id=self.session_id,
            agent=self.agent,
            type=EventType.FILE_EDITED,
            timestamp=time.time(),
            payload={"path": str(event.src_path), "op": "modified"},
        )
        try:
            # 只投递绑定方法；真正的 put_nowait 在 loop 线程执行。
            self._loop.call_soon_threadsafe(self._enqueue, ev)
        except RuntimeError:
            # loop 已关闭：丢弃，不抛到 watchdog 线程。
            pass


class ProcessSidecar:
    """进程旁路采集器。

    用法：
      sc = ProcessSidecar(pid=12345, watch_dir="/path", server_url="http://127.0.0.1:8080",
                          agent=AgentSource.CODEX)
      await sc.start()
    """

    def __init__(self, pid: int, watch_dir: str, server_url: str,
                 agent: AgentSource = AgentSource.CODEX,
                 session_id: str | None = None,
                 token: str | None = None):
        self.pid = pid
        self.watch_dir = watch_dir
        self.server_url = server_url.rstrip("/")
        self.agent = agent
        self.session_id = session_id or f"{agent.value}-{pid}-{int(time.time())}"
        self.token = token or settings.auth_token
        self._observer: Observer | None = None
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        self.dropped = 0
        self._stopping = False

    async def start(self) -> None:
        if not psutil.pid_exists(self.pid):
            raise RuntimeError(f"PID {self.pid} 不存在")
        self._loop = asyncio.get_running_loop()
        collector_stats["collector_running"] = True
        await self._send(Event(
            session_id=self.session_id, agent=self.agent,
            type=EventType.SESSION_START, timestamp=time.time(),
            payload={"pid": self.pid, "watch_dir": self.watch_dir},
        ))
        handler = _FileEventHandler(
            self.session_id, self.agent, self._loop, self._enqueue_from_loop)
        self._observer = Observer()
        self._observer.schedule(handler, self.watch_dir, recursive=True)
        self._observer.start()
        self._task = asyncio.create_task(self._drain())

    def _enqueue_from_loop(self, ev: Event) -> None:
        """在事件循环线程内入队；队列满只计数，不阻塞 watchdog。"""
        try:
            self._queue.put_nowait(ev)
        except asyncio.QueueFull:
            self.dropped += 1
            collector_stats["collector_dropped"] = self.dropped
            # 首次与每 100 次写一条丢弃审计，避免日志风暴。
            if self.dropped == 1 or self.dropped % 100 == 0:
                asyncio.create_task(self._send(Event(
                    session_id=self.session_id, agent=self.agent,
                    type=EventType.AGENT_STATUS, timestamp=time.time(),
                    payload={
                        "event": "collector_dropped",
                        "error_code": "E_COLLECTOR_QUEUE_FULL",
                        "dropped": self.dropped,
                    },
                )))
        collector_stats["collector_queue_size"] = self._queue.qsize()

    async def _drain(self) -> None:
        while True:
            ev = await self._queue.get()
            await self._send(ev)

    async def _flush(self) -> None:
        while True:
            try:
                ev = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            await self._send(ev)

    def _send_blocking(self, ev: Event) -> None:
        """阻塞发送（在线程池里跑）。带 token 头。"""
        url = f"{self.server_url}/events"
        data = json.dumps(ev.model_dump(mode="json")).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json",
                     "x-agentguard-token": self.token},
        )
        urllib.request.urlopen(req, timeout=5).read()

    async def _send(self, ev: Event) -> None:
        """异步发送：用 to_thread 包裹阻塞 urllib，避免卡事件循环。"""
        try:
            await asyncio.to_thread(self._send_blocking, ev)
        except Exception:
            # demo：失败静默；生产应重试/告警
            pass

    async def stop(self) -> None:
        """停止采集：observer → drain task → 有界 flush → session_end。"""
        self._stopping = True
        if self._observer:
            self._observer.stop()
            self._observer.join()
            self._observer = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        try:
            await asyncio.wait_for(self._flush(), timeout=1.0)
        except Exception:
            pass
        await self._send(Event(
            session_id=self.session_id, agent=self.agent,
            type=EventType.SESSION_END, timestamp=time.time(),
        ))
        collector_stats["collector_running"] = False
        collector_stats["collector_queue_size"] = self._queue.qsize()