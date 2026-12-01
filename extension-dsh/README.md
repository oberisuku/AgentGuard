# AgentGuard · DSH 插件（`@agentguard/dsh-plugin`）

> 本文件是**插件自述**，给其他 Agent/队友读：能力、边界、验证方式、已知问题都在这里。
> 契约以 `docs/handoff/DSH_PLUGIN_HANDOFF.md` 为准；过程决策见 `docs/handoff/COLLAB_LOG.md`；
> 任务规划见 `docs/handoff/ROADMAP.md`。

## 0. 一句话

运行在 **DSH Host 进程内**的 Cordis 插件，把 DeepSeek Harness 接入 AgentGuard Hub，
提供 **A 观测 / B 熔断 / C 控制编排** 三档能力。**深度来自插件钩子，不来自 MCP**
（MCP 是工具调用协议，不是监控/拦截协议）。

## 1. 当前状态（阶段 1，2026-12-01）

| 能力 | 状态 | 说明 |
|---|---|---|
| Hub WS 客户端（握手/重连/心跳/请求响应配对） | ✅ 已实测 | 连真实 Hub `ws://127.0.0.1:8080/ws/agent` |
| A 档观测（6 类事件上报） | ✅ 已实测（含**真实 DSH 宿主**） | 假宿主联调 + 装进 DSH 后真机复验，见 §6 |
| `message_added`（上下文消息/Merkle 叶子） | ❌ 未实现 | 缺 DSH 会话事件订阅 API，见 §7 待确认 |
| B 档熔断（`ask` + `approval/request` answerer 转发许可） | ⬜ 阶段 2 | 传输层已就绪，`requestPermit()` 可直接用 |
| C 档控制（`instruction` pause/resume 无损暂停） | ⬜ 阶段 3 | 目前收到指令**如实回 `ok:false`**，不假装执行 |
| 文件租约（协调跨 Agent 写互斥） | ⬜ 阶段 3 | `requestLease()` / `releaseLease()` 已实现 |

## 2. 交付形态与安装

本包是 **DSH bundle**（npm 包），不是"拷到某个目录"的插件：

- `package.json` 里 `dsh.bundle.patch` 指向 `cordis.patch.yml`，后者用 Loader patch
  语法插入插件行（`id: agentguard-dsh`、`name: @agentguard/dsh-plugin`）。
- Host 入口是 `src/index.js`，导出 `apply(ctx, config)` 与 `inject = ['tools']`。
- **安装由 `plugin_manager` 的 `install_bundle` 完成**（`target` = 本目录绝对路径）。
  装完用 `application` / `warnings` 字段判断是否生效；`restart-required` 表示要重启。

> ⛔ 三条禁令（官方要求）：不要手写 `$DSH_PROFILE_DIR/package.json` 或
> `cordis.patch.yml`；不要在 profile 目录跑 pnpm；不要靠改 `$DSH_HOME` 下的包来"修"问题。
> 本插件侧没有 `plugin_manager` 工具，安装这一步必须由负责人执行。

## 3. 配置（`cordis.patch.yml` 的 `config`）

| 键 | 默认 | 说明 |
|---|---|---|
| `hubUrl` | `ws://127.0.0.1:8080/ws/agent` | Hub 的 WS 地址（插件**出站**连接） |
| `token` | `dev-token-change-me` | 鉴权 token；也读环境变量 `AGENTGUARD_TOKEN` |
| `agentName` | `dsh` | `hello` 里的 agent 名，Hub 用它区分连接 |
| `heartbeatMs` | `10000` | 心跳间隔；同时让 Hub 续约本会话文件租约 |
| `reconnectMinMs` / `reconnectMaxMs` | `1000` / `30000` | 指数退避区间（带 ±20% 抖动） |
| `maxBuffer` | `500` | 断线期间事件缓冲上限，超限丢最旧并计数 |
| `reportEvents` | `true` | A 档总开关（关掉只剩连接与心跳，便于排障对照） |

配置校验是手写的（未导出 `Config`，避免依赖 `@deepseek-ai/schemastery`）；非法
`hubUrl` 会在激活时 `throw TypeError`。

## 4. 事件映射（A 档）

会话 id 规则：`dsh-<pid>-<startTs>:<agentId>`。前缀沿用契约 §4 的
`dsh-<pid>-<startTs>`，后缀是真实 agent id——这样**每个 agent 独立成会话**，
满足服务端 L1「同一会话内时间戳单调不减」的约束（混用会话会误触发熔断）。

| DSH 钩子 | 上报 `type` | `payload` |
|---|---|---|
| `agent/created` | `session_start` | `{agent_id, source, pid}` |
| `agent/disposed` | `session_end` | `{agent_id}` |
| `agent/status` | `agent_status` | `{state}`（`running/busy/streaming→turn_start`、`idle/done→turn_end`，未知值原样上报） |
| `tools/pre-execute`（waterfall） | `tool_pre_execute` | `{tool, args_digest, call_id}` |
| 同上且工具名像写操作 + 参数含路径 | `fs_write_intent` | `{path, mode:"write"}` |
| `tools/result`（emit） | `tool_result` | `{tool, ok, result_digest, call_id}` |

**隐私**：`args_digest` / `result_digest` 是 `sha256:<hex>`（对象先按键排序再序列化，
保证摘要稳定）。**原文不出本机**，符合契约 §4。

**只观测，不干预**：`tools/pre-execute` 里永远 `return next()`，不改参数、不改决策；
上报逻辑整体包在 `try/catch` 里——观测失败绝不影响工具调用本身。

## 5. 硬边界（必须进答辩口径）

1. **无 syscall 级写拦截**：`bash`/`pwsh` 写文件只能拦 tool（解析命令串，可绕过）或靠 OS 沙箱 ACL。
2. `fs/write-intent` 是**单槽**、默认被 `dsh-fs-observation-policy` 占用、语义是"版本守卫意图"而非 allow/deny（拒绝只能 `throw`）→ 本插件不接管它，一律走 `tools/pre-execute`。
3. `tools/pre-execute` **不能改写 arguments**（要改只能自己包一层工具）。
4. PTC `run_code` 模式下嵌套调用/审批受 deadline（默认 120s、上限 600s）→ **demo 关闭 PTC**。
5. 插件是**全权限受信代码**：装插件＝装任意代码，安装走审批，无能力沙箱。
6. 外部控制面无标准协议/鉴权：本项目自定义 WS + token，鉴权自己实现。

插件侧额外确认的两条（读安装包内实现得到，已实测其一）：

- `ctx.tools.guard()` 是**同步**的，不能承载需要 await 的 Hub 许可；需要许可时
  从 `tools/pre-execute` 返回 `{kind:'ask'}`，由 `approval/request` answerer 转发（阶段 2 方案）。
- `approval.request()` **必须在打开的回合内**调用（`turn/start` 之后、`turn/end` 之前），
  否则直接抛错；审批链本身**没有超时**，只受 `req.signal`（用户 stop / 回合取消）中止
  → 这就是"无损暂停"能成立、且不会永久挂死的机制基础。

## 6. 验证（不依赖 DSH 宿主）

```bash
# 1) 先起 Hub（需要 Python ≥3.10 环境，本机 server/.venv 已就绪）
cd server && .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080

# 2) 在另一个终端跑联调（Node ≥ 22，内置 WebSocket，无需 npm install）
cd extension-dsh && node test/e2e_hub.mjs
```

脚本用最小 `ctx` 桩模拟 Cordis 上下文，加载**真实**的 `src/index.js`、
`src/hub_client.js`、`src/hooks/observability.js`，连真实 Hub 跑：
`hello → agent/created → pre-execute(读/写) → tool_result → agent_status → permit → disposed`，
再回查 `/audit/{session}` 与 `/verify/{session}` 断言落库。

当前结果（2026-12-01，本机）：11 条事件落库、全部 `verdict=ok`、`/verify ok=true`、
退出码 0；另有 1 项**已知跨侧缺陷** `BUG-1`（见 §8）以 `⚠` 形式保留、不计失败。

> 该脚本**不能**替代"装进 DSH 后真跑"：`apply()` 是否被 Loader 正确激活、
> `ctx.on('tools/pre-execute')` 在真实宿主里的分发顺序，都需要安装后复验。

### 6.1 真实宿主复验（2026-12-01 20:51，已通过）

由负责人用 `install_bundle` 以 `link:I:/ict26/extension-dsh` 装入并启用后，在真实
DSH 会话里复验（审计库查询 `session_id LIKE 'dsh-%'`）：

```
#4 20:51:13  agent_status      ok  {"state":"turn_start"}
#5 20:51:21  tool_pre_execute  ok  {"tool":"pwsh","args_digest":"sha256:45cf…","call_id":"call_00_p18…"}
#6 20:51:24  tool_result       ok  {"tool":"pwsh","ok":true,"result_digest":"sha256:2aae…","call_id":"call_00_p18…"}
#7 20:51:29  tool_pre_execute  ok  {"tool":"pwsh","args_digest":"sha256:0f0d…","call_id":"call_00_IOv…"}
```

结论：`apply()` 在真实宿主被正确激活，`tools/pre-execute` / `tools/result` /
`agent/status` 三条钩子都能收到真实动作并落库；`/verify` 返回 `ok=true`。
会话 id 形如 `dsh-34804-1796129174:session-c74911eb-…`（pid + 插件启动时刻 + 真实 agent id）。

**已观察到的限制**：插件是**会话中途**启用的，而 `agent/created` 早已发生且**不会重放**，
所以这条会话没有 `session_start`。修法很简单（启用时枚举 `ctx.agents.list()` 给存活
agent 补一条 `session_start`），但改动要重启 DSH 才生效，已排到下一阶段一并做。

## 7. 待确认（需要 DSH 侧工具或负责人）

1. **`message_added` 从哪来**：A 档目前不上报上下文消息，导致 `/verify` 的 Merkle
   重放恒为空（`recomputed_root=""`），"上下文完整性"这条主线在 DSH 侧还缺数据源。
   需在具备 `cordis_inspect_query` 的环境确认会话事件（`session/*`、`assistant/message`）
   的订阅方式。
2. **`agent/status` 词表**：`turn_start/turn_end` 的映射是按常见词猜的；真机已见
   `turn_start` 正确产出，但完整词表仍需实测校准（尤其"回合结束"）。
3. ~~安装与复验~~ → **已由负责人于 2026-12-01 20:51 完成并复验通过**（见 §6.1）。

## 8. 已知问题

- **BUG-1（服务端，阻塞 B 档验收）**：`server/app/hub.py` 把 `permit_request` 包成
  `TOOL_PRE_EXECUTE` 事件，但 `server/app/rules/l4_behavior.py` 只对 `TOOL_CALLED`
  做黑名单/敏感路径校验 → 许可请求**永远 `allow`**，"危险命令被拒"演示不出来。
  已记入 `COLLAB_LOG.md`（`dsh · 缺陷`），联调脚本里对应断言标为 `⚠ BUG-1`。
- Demo 观感提示：Hub 只能看到**工具名 + 摘要**，看不到命令串；想演示"`rm -rf` 被拒"
  需要先定"按工具名粗粒度拒绝"还是"插件上报命令特征"的判定口径（同为 BUG-1 讨论项）。

## 9. 排障

| 现象 | 原因 / 处理 |
|---|---|
| 日志 `认证失败（4401）` | token 与 Hub 的 `AGENTGUARD_TOKEN` 不一致；这是配置问题，重试会被刻意放慢 |
| 一直 `重连` | Hub 没起（`curl http://127.0.0.1:8080/health` 验证），或端口不对 |
| 服务端 `attempt to write a readonly database` | Hub 的 `AGENTGUARD_DB` 指向了不可写目录；换路径（如 `--env AGENTGUARD_DB=...`） |
| `当前运行时没有全局 WebSocket` | Node < 22；升级 Node 或改用带 WS 客户端的运行环境 |
| 事件丢了 | 断线超过 `maxBuffer`；日志会打印丢弃条数 |

## 10. 设计取舍（为什么这样做）

- **纯 JS ESM、零构建**：本机无 `tsc`、npm registry 不可达，而 DSH 官方文档明确
  「Host-only bundle 无需依赖/构建工具」；用 JSDoc 注释保留类型信息。若日后工具链可用，
  可平移为 TS（`tsconfig.json` + `tsc → lib/`），接口不变。
- **出站连接 + token**：不用 `ctx.webServer.register` 做入站控制（那个 server 默认无鉴权）。
- **如实回执**：未实现的 `instruction` 回 `ok:false` 并带原因；宁可让 Hub 知道我们没做到，
  也不制造"能力假象"（§7 第 5 条）。
- **观测隔离**：所有上报都在 `try/catch` 内，插件不因安全的"观测侧"故障影响 Agent 本身。
