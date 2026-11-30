"""采集器包：负责从外部 Agent 采集事件，发给服务端核心。

两种采集器对应两层接入：
  - L1（深）：CodeArts 通过 Hook/MCP 主动发事件，不需要采集器（事件直接进 REST 端点）。
  - L2（广）：进程旁路采集器，监控 dsh 等不开放扩展的 Agent。

本包实现 L2。L1 的事件入口在 api/routes.py 的 /events 端点。
"""
from .process_sidecar import ProcessSidecar

__all__ = ["ProcessSidecar"]