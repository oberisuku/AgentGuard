"""AgentGuard 服务端包。

模块划分：
- main.py        : FastAPI 入口（REST：事件接收、审计查询、回滚、报告）
- mcp_server.py  : MCP server 入口（把 REST 能力包装成 MCP 工具给 CodeArts 调用）
- config.py      : 配置（从环境变量读取）
- models.py      : Pydantic 事件/响应模型（数据契约）
- merkle.py      : Merkle 树实现（上下文完整性校验的核心数据结构）
- audit.py       : SQLite 审计库（存事件、快照、根哈希）
- rules/         : 规则引擎（L1 结构 / L2 哈希 / L4 行为）
- collectors/    : 数据采集器（L2 进程旁路：监控 dsh 等外部 Agent）
- api/           : REST 路由分组
"""