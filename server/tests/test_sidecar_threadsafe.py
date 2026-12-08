"""F-017：旁路采集器线程安全测试。

覆盖：
- 后台线程只通过 call_soon_threadsafe 投递，事件最终进入 loop 侧队列；
- 队列满 → 丢弃计数递增，首次写一条丢弃审计（E_COLLECTOR_QUEUE_FULL）；
- stop() 有界 flush 队列并写 session_end，指标置为停止。
"""
import asyncio
import os

from _sandbox_loop import run

from app.collectors.process_sidecar import ProcessSidecar, collector_stats
from app.models import AgentSource, Event, EventType


def _event(index: int) -> Event:
    return Event(
        session_id="sidecar-test", agent=AgentSource.CODEX,
        type=EventType.FILE_EDITED, timestamp=1.0 + index,
        payload={"path": f"file-{index}.txt", "op": "modified"},
    )


def test_enqueue_from_worker_thread(tmp_path):
    run(_thread_enqueue(str(tmp_path)))


async def _thread_enqueue(watch_dir):
    sidecar = ProcessSidecar(
        os.getpid(), watch_dir, "http://127.0.0.1:9", token="test-token")
    loop = asyncio.get_running_loop()

    def worker():
        for index in range(5):
            # 只投递绑定方法；真正的 put_nowait 在 loop 线程执行。
            loop.call_soon_threadsafe(sidecar._enqueue_from_loop, _event(index))

    await asyncio.to_thread(worker)
    await asyncio.sleep(0.05)
    assert sidecar._queue.qsize() == 5


def test_queue_full_counts_and_audits():
    run(_queue_full())


async def _queue_full():
    sidecar = ProcessSidecar(
        os.getpid(), ".", "http://127.0.0.1:9", token="test-token")
    sidecar._queue = asyncio.Queue(maxsize=1)
    sent = []

    async def fake_send(ev):
        sent.append(ev)

    sidecar._send = fake_send
    sidecar._enqueue_from_loop(_event(0))  # 入队成功
    sidecar._enqueue_from_loop(_event(1))  # 第一次丢弃 → 写审计
    sidecar._enqueue_from_loop(_event(2))  # 第二次丢弃 → 只计数

    assert sidecar.dropped == 2
    assert collector_stats["collector_dropped"] == 2
    await asyncio.sleep(0.02)
    assert any(
        e.payload.get("error_code") == "E_COLLECTOR_QUEUE_FULL" for e in sent
    )


def test_stop_flushes_and_marks_stopped():
    run(_stop())


async def _stop():
    sidecar = ProcessSidecar(
        os.getpid(), ".", "http://127.0.0.1:9", token="test-token")
    sidecar._observer = None
    sidecar._task = None
    sidecar._queue.put_nowait(_event(0))
    sidecar._queue.put_nowait(_event(1))
    sent = []

    async def fake_send(ev):
        sent.append(ev)

    sidecar._send = fake_send
    await sidecar.stop()

    assert [e.type for e in sent] == [
        EventType.FILE_EDITED, EventType.FILE_EDITED, EventType.SESSION_END,
    ]
    assert collector_stats["collector_running"] is False