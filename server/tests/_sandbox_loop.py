"""沙箱环境运行协程的事件循环辅助。

本沙箱禁止 localhost socket（socket.socketpair() 抛 WinError 10051），而
Windows 的 ProactorEventLoop 在构造时用 socketpair 创建 self-pipe，导致
asyncio.run() 直接失败。此处提供一个去 self-pipe 的事件循环：

  - _make_self_pipe 用无副作用的占位对象替代 socketpair（fileno 返回 -1，
    使 signal.set_wakeup_fd(-1) 仅禁用唤醒 fd，不产生真实 fd）
  - _close_self_pipe / _loop_self_reading 置空
  - aiosqlite 后台线程经 call_soon_threadsafe 投递结果，因无 self-pipe 无法唤醒
    select，故用周期 keepalive 定时器让 select 不无限阻塞，及时处理跨线程回调

仅用于测试；生产代码仍走标准 asyncio.run / uvicorn。
"""
from __future__ import annotations

from asyncio import windows_events

_KEEPALIVE = 0.005  # 秒：越短唤醒越快，越长调度开销越低


class _DummySelfPipe:
    """代替 self-pipe 两端的占位对象，仅暴露构造期/唤醒期用到的最小接口。"""

    def fileno(self) -> int:
        return -1

    def send(self, *args, **kwargs) -> int:
        return 1

    def recv(self, *args, **kwargs) -> bytes:
        return b""

    def close(self) -> None:
        return

    def setblocking(self, *args, **kwargs) -> None:
        return


class SandboxLoop(windows_events.ProactorEventLoop):
    def _make_self_pipe(self):
        # 跳过 socketpair；self-pipe 两端用占位对象
        self._ssock = _DummySelfPipe()
        self._csock = _DummySelfPipe()

    def _close_self_pipe(self):
        pass

    def _loop_self_reading(self, f=None):
        # 无 self-pipe 可读，不注册 recv，也不重新调度
        return

    def run_forever(self):
        self._keepalive()
        super().run_forever()

    def _keepalive(self):
        if self._stopping or self.is_closed():
            return
        self.call_later(_KEEPALIVE, self._keepalive)


def run(coro):
    """在当前线程用去 self-pipe 的循环运行一个协程并返回其结果。"""
    loop = SandboxLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()