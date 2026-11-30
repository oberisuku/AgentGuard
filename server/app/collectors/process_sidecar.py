"""进程旁路采集器（L2 接入）：监控 dsh 等外部桌面 Agent。

工作原理：
  1. 绑定目标进程 PID（用 psutil）。
  2. 监控该进程及其子进程对文件的写（用 watchdog 监听工作目录）。
  3. 周期性解析该 Agent 的会话存储文件，产出 MESSAGE_ADDED 事件。
  4. 把事件 POST 给服务端核心（走同一个 /events 端点）。

能力限制（相对 L1）：
  - 没有 Hook，做不到"编辑前拦截"，只能事后检测 + kill 进程级熔断。
  - 上下文采集依赖解析各 Agent 的存储格式，每个 Agent 要写一个适配器。
  - demo 只实现 dsh 的文件改动监控 + 占位的上下文解析。

为什么仍然有价值：
  - 覆盖不支持扩展的 Agent（广度）。
  - 跨 Agent 冲突检测：L2 监控到 dsh 改某文件，同时 L1 报告 CodeArts 也在改
    → 服务端判定冲突 → 暂停一方。这是"CodeArts 作为所有 Agent 协调中枢"的叙事点。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import psutil
import urllib.request
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from ..models import AgentSource, Event, EventType


class _FileEventHandler(FileSystemEventHandler):
    """watchdog 的事件处理器：文件改动时产出一个 FILE_EDITED 事件。

    watchdog 在后台线程跑，所以这里把事件塞进 asyncio 队列，
    由主协程取出并发给服务端。
    """

    def __init__(self, session_id: str, queue: asyncio.Queue):
        super().__init__()
        self.session_id = session_id
        self.queue = queue

    def on_modified(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        ev = Event(
            session_id=self.session_id,
            agent=AgentSource.DSH,
            type=EventType.FILE_EDITED,
            timestamp=time.time(),
            payload={"path": str(event.src_path), "op": "modified"},
        )
        # put_nowait 不会阻塞；队列满会丢，demo 可接受。
        try:
            self.queue.put_nowait(ev)
        except asyncio.QueueFull:
            pass


class ProcessSidecar:
    """进程旁路采集器。

    用法：
      sc = ProcessSidecar(pid=12345, watch_dir="/path/to/dsh/work",
                          server_url="http://127.0.0.1:8080")
      await sc.start()   # 后台跑
      ...
      await sc.stop()
    """

    def __init__(self, pid: int, watch_dir: str, server_url: str,
                 session_id: str | None = None):
        self.pid = pid
        self.watch_dir = watch_dir
        self.server_url = server_url.rstrip("/")
        self.session_id = session_id or f"dsh-{pid}-{int(time.time())}"
        self._observer: Observer | None = None
        self._task: asyncio.Task | None = None
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)

    async def start(self) -> None:
        """启动监控：校验进程存在 → 启动文件监听 → 启动发送协程。"""
        if not psutil.pid_exists(self.pid):
            raise RuntimeError(f"PID {self.pid} 不存在")
        # 发一个 SESSION_START 事件
        await self._send(Event(
            session_id=self.session_id, agent=AgentSource.DSH,
            type=EventType.SESSION_START, timestamp=time.time(),
            payload={"pid": self.pid, "watch_dir": self.watch_dir},
        ))
        # 启动 watchdog
        handler = _FileEventHandler(self.session_id, self._queue)
        self._observer = Observer()
        self._observer.schedule(handler, self.watch_dir, recursive=True)
        self._observer.start()
        # 启动发送协程
        self._task = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        """从队列取事件并发给服务端。"""
        while True:
            ev = await self._queue.get()
            await self._send(ev)

    async def _send(self, ev: Event) -> None:
        """把事件 POST 到服务端 /events。同步 urllib 包一层异步，demo 够用。"""
        url = f"{self.server_url}/events"
        data = json.dumps(ev.model_dump(mode="json")).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            # demo：失败静默，生产应重试/告警
            pass

    async def stop(self) -> None:
        """停止监控。"""
        if self._observer:
            self._observer.stop()
            self._observer.join()
        if self._task:
            self._task.cancel()
        await self._send(Event(
            session_id=self.session_id, agent=AgentSource.DSH,
            type=EventType.SESSION_END, timestamp=time.time(),
        ))