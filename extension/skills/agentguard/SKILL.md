---
name: agentguard
description: Agent 安全监护技能：审计、回滚、安全报告。通过 MCP 调用 agentguard-mcp 服务端。
---

# AgentGuard 技能

本技能封装 AgentGuard 的三个核心交互命令，供 CodeArts 智能体调用。
底层通过 MCP 连接 `agentguard-mcp` 服务端（见 server/）。

## 命令

### /audit
查询当前会话的审计记录。
- 参数：`session_id`（可选，默认当前会话），`limit`（默认 50）
- 调用 MCP 工具：`audit`
- 输出：该会话所有事件及其判定（ok/suspicious/block），按时间倒序。

### /rollback
把当前会话回滚到指定的可信快照。
- 参数：`snapshot_id`
- 调用 MCP 工具：`snapshots` 列出可选快照 → 选一个 → 调用服务端 `/rollback`。
- 文件内容恢复复用 CodeArts 内置 Checkpoint；本技能只重置上下文基线。

### /report
生成当前会话的安全报告。
- 参数：`session_id`（可选，默认当前会话）
- 调用 MCP 工具：`report`
- 输出：事件总数、熔断次数、告警次数、总体判定、建议。

## 使用前置条件

1. `agentguard-mcp` 服务端已在华为云 ECS 上运行（或本地 8080）。
2. 在 CodeArts 设置 → MCP 中添加 `agentguard` 连接，指向服务端。
3. Hook 插件（extension/hooks）已加载，事件正在采集。
4. 规则文件（extension/rules/agentguard.yaml）已配置。