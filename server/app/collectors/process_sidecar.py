"""进程旁路采集器（L2 接入）：监控 dsh / codex 等外部桌面 Agent 的文件改动。

工作原理：
  1. 绑定目标进程 PID（psutil 校验存在）。
  2. 用 watchdog 监听工作目录的文件改动。
  3. 把事件 POST 给服务端 /events（带 x-agentguard-token 头，异步发送不阻塞事件循环）。

2026-12-01 修复（dsh 指出的 OQ-5）：
  - 发送事件时**补上 x-agentguard-token**，否则 401、事件一条都进不来。
  - urllib 的阻塞调用用 asyncio.to_thread 包起来，避免卡住事件循环。

说明：DSH 从 2026-12-01 起改为 Cordis 插件（L1 深），本采集器主要用于 codex 等
无插件能力的外部 Agent（L2 广）。
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.request
from pathlib import Path

import psutil
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from ..config import settings
from ..models import AgentSource, Event, EventType


class _FileEventHandler(FileSystemEventHandler):
    """watchdog 事件处理器：文件改动时产出 FILE_EDITED 事件塞进 asyncio 队列。

    watchdog 在后台线程运行，不能直接 await，所以用 put_nowait 投递到队列。
    """

    def __init__(self, session_id: str, agent: AgentSource, queue: asyncio.Queue):
        super().__init__()
        self.session_id = session_id
        self.agent = agent
        self.queue = queue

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
            self.queue.put_nowait(ev)
        except asyncio.QueueFull:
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
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)

    async def start(self) -> None:
        if not psutil.pid_exists(self.pid):
            raise RuntimeError(f"PID {self.pid} 不存在")
        await self._send(Event(
            session_id=self.session_id, agent=self.agent,
            type=EventType.SESSION_START, timestamp=time.time(),
            payload={"pid": self.pid, "watch_dir": self.watch_dir},
        ))
        handler = _FileEventHandler(self.session_id, self.agent, self._queue)
        self._observer = Observer()
        self._observer.schedule(handler, self.watch_dir, recursive=True)
        self._observer.start()
        self._task = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        while True:
            ev = await self._queue.get()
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
        if self._observer:
            self._observer.stop()
            self._observer.join()
        if self._task:
            self._task.cancel()
        await self._send(Event(
            session_id=self.session_id, agent=self.agent,
            type=EventType.SESSION_END, timestamp=time.time(),
        ))