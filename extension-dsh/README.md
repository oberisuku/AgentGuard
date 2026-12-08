# AgentGuard · DSH 插件（`@agentguard/dsh-plugin`）

> 本文件是**插件自述**，给其他 Agent/队友读：能力、边界、验证方式、已知问题都在这里。
> 契约以 `docs/handoff/DSH_PLUGIN_HANDOFF.md` 为准；过程决策见 `docs/handoff/COLLAB_LOG.md`；
> 任务规划见 `docs/handoff/ROADMAP.md`。

## 0. 一句话

运行在 **DSH Host 进程内**的 Cordis 插件，把 DeepSeek Harness 接入 AgentGuard Hub，
提供 **A 观测 / B 熔断 / C 控制编排** 三档能力。**深度来自插件钩子，不来自 MCP**
（MCP 是工具调用协议，不是监控/拦截协议）。

## 1. 当前状态（R-1 修复后，2026-12-08）

| 能力 | 状态 | 说明 |
|---|---|---|
| Hub WS 客户端（握手/重连/心跳/请求响应配对/事件回执） | ✅ 已实测 | 连真实 Hub；`event_ack`、`lease_release_ack` 已接 |
| A 档观测（6 类事件上报） | ✅ 已实测（含**真实 DSH 宿主**） | 假宿主联调 + 装进 DSH 后真机复验，见 §6 |
| B 档文件拦截（`tools/pre-execute` await permit） | ✅ 已实现并 e2e 通过 | 文件类必带 `operation` + `path`；deny/超时 → 阻断 |
| B 档命令拦截（`pwsh`/`bash` 等） | ✅ 已实现，**默认关闭** | D-6 裁决 A2：**工具名级**、名单可配；`guardCommands=false` 时不请求许可 |
| 追加授权闭环（`ask` → 申请 → 人工确认 → 重放） | ✅ 已实现并 e2e 通过 | 非 TTY 下默认拒绝（fail-closed） |
| 文件租约（申请/释放/资源身份/请求级 id） | ✅ 已实现 | `request_id` 精确配对，缺失时回退 FIFO；释放优先 `lease_id` |
| C 档控制（`instruction` pause/resume） | ❌ 未实现（D-5 已决） | 保持 `control=false`；指令**如实回 `ok:false` + `E_CAPABILITY_UNSUPPORTED`**；**真实无损暂停未实现** |
| `message_added`（上下文消息/Merkle 叶子） | ✅ 已实现，**默认关闭** | 数据源 `session/event`（OQ-10 已查证）；开启会上报消息正文 |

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
| `taskId` | `""` | 会话要绑定的任务；空则不做绑定（未绑定会被 Hub deny） |
| `clientOs` | 按真实平台 | `windows`/`posix`；**D-01**：缺省由 `process.platform` 推断，不得写死 posix |
| `workspaceRoot` | 宿主 cwd | **D-01**：本次工作区根，参与服务端路径裁决 |

桌面启动脚本可在子进程内设置 `AGENTGUARD_DSH_WS` 和 `AGENTGUARD_DSH_TASK`，覆盖安装配置的 Hub WS 地址与任务 ID。REST 地址由 `AGENTGUARD_HTTP` 另行控制；连接共享 Hub 时应让 REST 和 WS 指向同一实例。启动配置变更需退出并重启宿主。
| `host` | `<hostname>-dsh` | **D-01**：宿主标识，写入审计 |
| `guardCommands` | `false` | **D-06（D-6 A2）**：命令类工具是否纳入 B 档；**只按工具名**判定 |
| `commandGuardList` | `[pwsh,bash,shell,exec,run,command,terminal]` | 命令工具名单（可配置；名单外一律放行） |
| `requireBinding` | `false` | 是否要求**本地**绑定成功才放行；权威判定在 Hub（见 §8 事故） |
| `reportMessages` | `false` | **OQ-10 / D-12**：是否上报 `message_added`（**会上报消息正文**）。**本仓库 demo 配置已置 `true`**，生产默认 `false` |
| `permitTimeoutMs` | `8000` | **D-05**：许可缺省超时；`0` = 无限期（无损暂停） |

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
| `tools/pre-execute`（waterfall） | `tool_pre_execute` | `{tool, args_digest, call_id, operation?}`；文件工具缺路径时额外带 `path_missing:true`（D-02/F-018） |
| 同上且工具名像写操作 + 参数含路径 | `fs_write_intent` | `{path, mode:"write"}` |
| `tools/result`（emit） | `tool_result` | `{tool, ok, result_digest, call_id}` |
| B 档 ask 闭环 | `approval_asked` | `{tool, reason, path?, operation?}` |
| B 档 ask 闭环 | `approval_decided` | `{decision, tool, by:"hub"\|"user", path?}` |
| `session/event`（`user`/`assistant`/`system`-`/message`） | `message_added` | `{message:{role, content, timestamp}, message_id, sequence}`；**默认关闭**，`reportMessages=true` 才上报 |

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
7. **命令拦截是"工具名级"的**（D-6 裁决 A2）：只有 `guardCommands=true` 且工具名在
   `commandGuardList` 名单内才请求许可。**不得宣称"命令内容级/系统调用级"拦截**；
   默认配置下命令工具完全放行。
8. **C 档未实现**（D-5 已决：本期不做真实暂停）：hello 声明 `capabilities.control=false`；
   收到 `instruction` 一律回 `ok:false` + `error_code=E_CAPABILITY_UNSUPPORTED`。
   **不得宣称 pause/resume 已执行、不得宣称"真实无损暂停已实现"**；口径只能是
   "指令可下发、状态可查、失败/超时可追溯"。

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
`src/hub_client.js`、`src/hooks/*`，连真实 Hub 跑完整链路。**D-07 之后它自带任务生命周期**：

1. `POST /tasks` 自建唯一任务（`client_os` / `workspace_root` 显式）；
2. `POST /tasks/{id}/permissions` 设 **`<root>/*` 可写**、**`<root>/readonly/*` 只读**
   （权限规则是规范身份的 glob：只写目录本身**不覆盖**其下文件）；
3. `POST /sessions/{id}/bind` 显式绑定（带路径上下文）；
4. 依次验证：读/写放行 → 越界写入 deny → 只读路径写 `ask`（**n 路径**：未确认 → 工具不执行）→
   **D-13 确认闭环（y 路径：确认后放行、授权行生效；故障注入：confirm 失败 → `E_CONFIRM_FAILED` 且不执行）** →
   命令类默认不拦 → 租约授予/释放 → **并发租约按 `request_id` 不串配（D-09）** →
   **`guardCommands=true` 时名单内走许可、名单外放行（D-06）** →
   **BUG-1 复测**（黑名单工具 permit 必须 deny）→ `session/event → message_added`（OQ-10）→
   `/audit` 落库 → `event_ack` 全 ok → `/verify` ok；
5. `finally` 调 `DELETE /tasks/{id}`（admin token）并删临时目录。

**当前结果（2026-12-08，本机）**：连续两次运行均 **退出码 0**、全部断言通过；
`/audit` **21 条**（含 `message_added`）、`/verify ok=true`；服务端访问日志可见
`POST /tasks/{id}/authorizations/{aid}/confirm 200`；BUG-1 复测为 `deny`（见 §8）。

> 该脚本**不能**替代"装进 DSH 后真跑"：`apply()` 是否被 Loader 正确激活、
> `ctx.on('tools/pre-execute')` 在真实宿主里的分发顺序，仍需安装后复验（§6.1 是 2026-12-01 的复验记录）。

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

## 7. 待确认（需要 DSH 侧工具或负责人/契约裁决）

1. ~~`message_added` 从哪来~~ → **已查证（OQ-10，2026-12-08）**：数据源是
   `ctx.on('session/event', (session, event) => …)`，消息事件为 `user/message` /
   `assistant/message` / `system/message`（`event.data.content` 或
   `event.data.message.content`）。已实现为 `reportMessages`（代码默认 `false`；
   **本仓库 demo 配置已按 D-12 置 `true`**，生产保持 `false`）。
2. **`agent/status` 词表**：`turn_start/turn_end` 的映射是按常见词猜的；真机已见
   `turn_start` 正确产出，但完整词表仍需实测校准（尤其"回合结束"）。
3. ~~安装与复验~~ → **已由负责人于 2026-12-01 20:51 完成并复验通过**（见 §6.1）。
4. ~~D-4 租约释放/资源身份~~ → **已实现（D-09）**：`lease_request` 带 `request_id`，
   服务端回显后精确配对，缺失则回退 FIFO；释放优先 `lease_id`。
5. ~~D-6 命令工具范围~~ → **已裁决 A2 并实现**：工具名级、名单可配、默认关闭。
6. **D-5 C 档**：已决本期不做真实暂停；前置条件（B 档真机通过、D-2 入口、断线/取消兜底、
   回合生命周期）未完成前不开工。
7. **D-2 宿主审批入口**：`tools/pre-execute` 内 await permit 是当前实现；
   `approval/request` answerer 方案仍未切换，**未裁决前不得单方面改写** §5.3。

## 8. 已知问题

- **D-13（真机 e2e 发现，已修）**：ask 确认闭环有两个缺陷——(1) Windows 上
  `localhost` 可能解析到 `::1` 而 uvicorn 只监听 `127.0.0.1` → `fetch failed`；
  (2) 确认失败时抛裸异常，`fetch failed` 被当成业务错误。修复：
  REST 基地址统一 `127.0.0.1`（`normalizeRestBase`，禁止 localhost）；`confirmAuthorization`
  **任何失败都返回** `{ok:false, error_code:'E_CONFIRM_FAILED', reason}`；拦截层据此
  **保持拒绝**（工具不执行）并上报 `approval_decided{decision:'deny', by:'confirm_failed'}`。
- **绑定重试（2026-12-08 真机观察，已修）**：插件启用时若 Hub 未启动，`bindSession` 失败后
  原来会**缓存失败结果**→ 后续永远未绑定（表现为所有文件操作被 Hub 按
  `E_UNBOUND_SESSION` 拒）。修复：失败的绑定**不缓存**，并在 Hub 每次 `hello_ack`
  （含重连）时对已知会话**重新绑定**。
- **BUG-1（服务端）→ 已修复并复测通过（2026-12-08）**：codearts 在
  `server/app/rules/l4_behavior.py` 中让 `TOOL_PRE_EXECUTE` 与 `TOOL_CALLED` 同等处理，
  并新增 `dangerous_tokens`。本插件的 e2e 直接复测：`permit(tool=rm, operation=write)`
  返回 **`deny`**（旧版返回 `allow`）。断言保留在脚本里作为回归保护。
- **2026-12-08 事故：插件把宿主的文件操作全部拦死（已修）**。上一版 `intercept.js` 在
  “会话未绑定”时**本地无条件抛错**，而插件正是运行在 DSH 宿主里、且 `taskId` 未配置
  → 该宿主所有 agent 的 `read`/`write` 全被拒（实测报错：
  `AgentGuard 会话未绑定任务（fail-closed），拒绝文件操作`）。修复：
  1. 绑定校验改为**显式开关** `requireBinding`（默认 `false`）——未绑定的裁决交还 Hub
     （服务端会返回 `deny` + `E_UNBOUND_SESSION`），插件不再自行发明拒绝；
  2. 插件在**会话中途启用**时补发起绑定（枚举既有 `ctx.agents.list()`），
     并在 `bind` 请求里带上 `client_os` / `workspace_root` / `host`。
  仍保留的语义：`requireBinding=true` 时本地硬拒绝（给需要"零信任默认"的部署用）。
- Demo 观感提示：Hub 只能看到**工具名 + 摘要（或危险 token 特征）**，看不到命令原文；
  这是 §4 隐私约束的结果，答辩时按 §5 第 1、7 条如实说明。
- **`message_added` 默认关闭**（`reportMessages=false`）：开启后会向 Hub 上报消息正文，
  由服务端 `/verify` 重放 Merkle 树。**是否上报正文属隐私/答辩口径决策**，需负责人或
  codearts 确认后再开；未开启时 `/verify` 的 `recomputed_root` 为空、校验恒 `ok`（空转）。
- **C 档如实缺项**（D-5）：`pause/resume` 未实现真实挂起；`instruction` 只回
  `ok:false`。答辩口径："指令可下发、状态可查、失败可追溯；真实无损暂停未实现"。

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
