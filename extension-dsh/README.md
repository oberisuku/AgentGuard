# AgentGuard · DSH 插件（`@agentguard/dsh-plugin`）

> 本文件是**插件自述**，给其他 Agent/队友读：能力、边界、验证方式、已知问题都在这里。
> 契约以 `docs/handoff/DSH_PLUGIN_HANDOFF.md` 为准；过程决策见 `docs/handoff/COLLAB_LOG.md`；
> 任务规划见 `docs/handoff/ROADMAP.md`。

## 0. 一句话

运行在 **DSH Host 进程内**的 Cordis 插件，把 DeepSeek Harness 接入 AgentGuard Hub，
提供 **A 观测 / B 熔断 / C 控制编排** 三档能力。**深度来自插件钩子，不来自 MCP**
（MCP 是工具调用协议，不是监控/拦截协议）。

空间模式连接使用成员执行令牌，并启用 `workspaceRegistration: true` 或 `AGENTGUARD_DSH_MODE=spaces`。工作区登记后在网页「待处理」确认。组织正文策略和本轮跨机验收范围见 [空间模式交付与验收](../docs/RELEASE_HANDOFF_2026-12-12.md)。

## 1. 当前状态（B17f + 4 项裁决落地后，2026-12-09）

> 2026-12-09 用户裁决：**1-A**（`soft_risk_tokens` 不参与裁决，只审计）、**2-C**（服务端策略只能更严）、
> **3-A**（解析失败按 ask 保守处理，deny 优先）、**4-A**（Windows 只读 cmdlet 进 `allow_tokens`）。
> 本插件已按裁决实现；服务端侧 `B17c/B17d` 已交付（拦截面可给出三态裁决），见 §6.2 的实测矩阵。

| 能力 | 状态 | 说明 |
|---|---|---|
| Hub WS 客户端（握手/重连/心跳/请求响应配对/事件回执） | ✅ 已实测 | 连真实 Hub；`event_ack`、`lease_release_ack` 已接 |
| A 档观测（6 类事件上报） | ✅ 已实测（含**真实 DSH 宿主**） | 假宿主联调 + 装进 DSH 后真机复验，见 §6 |
| B 档文件拦截（`tools/pre-execute` await permit） | ✅ 已实现并 e2e 通过 | 文件类必带 `operation` + `path`；deny/超时 → 阻断 |
| B 档命令拦截（`pwsh`/`bash` 等） | ✅ 已实现，**B15 起默认开** | **工具名级** + 风险特征 `destructive/risk_tokens`；名单外只观测放行 |
| **命令三态裁决（B17f + 服务端 B17c/B17d）** | ✅ 已实现并 e2e/实测通过 | 词表拆 `deny/ask/allow`（服务端 `CommandPolicy` 优先、本地兜底）；`deny > unparsable > ask > allow > unknown`；permit 帧补 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`；**命令位 vs 参数位分离**修复引号误报 |
| **离线兜底（AC11）** | ✅ 已实现并单测/e2e 通过 | Hub 不可达时：高危 `deny`、只读 `allow`、可疑走**本地人工审批**；事件标 `offline_fallback/by=offline_fallback`；`ABORTED`（用户取消）不算离线；**文件类仍 fail-closed** |
| **ask 停等（B07）** | ✅ 已实现并 e2e 通过（B05 真实审批端点） | 宿主 `approval` seam > answerer（stdin，可注入）> Hub 轮询，**先到者为准**；批准继续、拒绝终止、超时 `E_APPROVAL_TIMEOUT` 不放行；插件**不 decide** |
| **命令级 ask 闭环（AC2/AC10）** | ✅ 已实现并 e2e 通过 | 命令（无 path）→ 服务端建 `tool:<工具名>` 审批单 → 管理员 decide → 插件轮询到 `Approved` → **重放 permit（同 call_id）** 消费一次性审批 → 执行；拒绝/超时不执行 |
| **批准后审批事实注入（TC-C2/C5）** | ✅ 已实现并单测/e2e 通过，**真机待复验** | `by=hub` 的批准在放行后通过 `agent.inject()` 注入"已获人工审批（编号 #X）"上下文，让模型回复如实呈现；**不含命令原文**；宿主不支持时降级为日志 |
| **命令纳管提醒（B15）** | ✅ 已实现（e2e 验文案与通道调用） | 工具名/风险特征/纳管状态/结论；宿主通知服务不存在时退到插件日志（**真机可见性未验证**） |
| 文件租约（申请/释放/资源身份/请求级 id） | 已接入文件拦截 | 受管读写使用独立调用租约；审批等待释放，重放重新申请；结果回执后释放，断线按 TTL 失效。双宿主回环已验证，真实 IDE 与 DSH 互斥验收见 M02。 |
| C 档控制（`instruction` pause/resume） | ❌ 未实现（D-5 已决） | 保持 `control=false`；指令**如实回 `ok:false` + `E_CAPABILITY_UNSUPPORTED`**；**真实无损暂停未实现** |
| `message_added`（上下文消息/Merkle 叶子） | ✅ 已实现，**默认关闭** | 数据源 `session/event`（OQ-10 已查证）；开启会上报消息正文；**T15** 起带消息追加序号 `sequence` |
| **T15 消息追加序号** | ✅ 已实现并 e2e/自测通过 | `sequence` **只按消息 +1**（非消息事件不计数）；`source_seq` 仅追溯；`sequence_semantics="message_append"`；`message_id` 去重不变 |
| **T16 数据源策略声明** | ✅ 已实现并 e2e/自测通过 | `reportMessages` 是**显式开关**；`report_body=on/off` 同时写进 `hello` 与 `session_start`；关闭正文时不发 `message_added`（诚实降级、不假通过） |
| **T21 操作账本三段** | ✅ 上报侧已实现并 e2e 通过 | 观测/许可/执行结果三段共用同一 `operation_id`（`call_id` 或稳定标识）；结果段 `state=success\|fail\|not_executed`，被拦时**不伪造成功** |
| **T22 写前快照 + 回滚写回** | ✅ 已实现并自测通过（跨机联调待服务端 SX-22） | 写前采集文件内容随 `fs_write_intent` 上传（`write_intent/operation_id/path/content/content_digest`）；**只**在服务端下发 `rollback*` 指令时写回，写回后自校验摘要 |
| **T23 语义判定输入** | ✅ 消息流已可供判定 | 正文是否上报由 T16 开关决定；关态由服务端产出显式"未判定"（不误判） |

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
| `host` | `<hostname>-dsh` | **D-01**：宿主标识，写入审计 |
| `guardCommands` | **`true`（B15 起）** | 命令类工具是否纳入 B 档；**只按工具名**判定，显式 `false` 才关闭（关闭=仅观测）。**决定 2-C**：服务端下发的值只能把它"更严"（本地关 + 服务端开 → 生效 on），不能远端静默关掉 |
| `commandGuardList` | `[pwsh,bash,shell,exec,run,command,terminal]` | 命令工具名单（可配置；名单外一律放行）。**决定 2-C**：生效名单 = 本地 ∪ 服务端（远端可加、不可减） |
| `deny_tokens` / `ask_tokens` / `allow_tokens` | 内置默认（spec 10.4.1 + Windows 只读 cmdlet） | **B17f + 决定 4-A**：命令三态词表（本地兜底；在线以服务端 `/policy/command-guard` 为准）。`allow_tokens` 支持 `git status` 这类短语（按连续 token 二元组匹配），并含 `Get-ChildItem/Get-Content/Write-Output` 等**只读** cmdlet |
| `unknown_action` / `out_of_list_action` | `ask` / `allow` | **B17f**：名单内未知 / 名单外的默认动作（`allow\|ask\|deny`），只用于本地兜底与提示 |
| `readonly_task_command_action` / `unparsable_action` | `ask` / `ask` | **B17f**：只读任务跑写类命令 / 命令不可解析的动作（`ask\|deny`）。只读任务的权威判定在服务端 L5 |
| `risk_tokens_version` | `dsh-risk-2026-12` | **B17f**：词表版本；服务端策略下发时以服务端为准（审计可追溯） |
| `commandPolicyRefreshMs` | `300000` | **B17f**：策略拉取间隔（握手时必拉一次；`0` = 只在握手时拉） |
| `commandPolicyFetch` | `true` | **B17f**：是否允许向服务端拉策略；纯离线演示可关（只用本地/内置词表） |
| `offlineFallback` | **`true`** | **AC11**：Hub 不可达时命令类是否按本地策略兜底（高危 deny / 只读 allow / 可疑本地审批）。显式 `false` 恢复旧行为（一律 fail-closed） |
| `requireBinding` | `false` | 是否要求**本地**绑定成功才放行；权威判定在 Hub（见 §8 事故） |
| `reportMessages` | `false` | **OQ-10 / D-12 / T16**：是否上报 `message_added`（**会上报消息正文**）。**本仓库 demo 配置已置 `true`**，生产默认 `false`。它的取值同时决定上报给服务端的 `report_body=on/off` 声明（声明与实际行为永远同源） |
| `reportSnapshots` | `true` | **T22**：写类工具执行**前**是否采集目标文件内容并随 `fs_write_intent` 上传（跨机回滚的唯一快照来源）。关掉则服务端只能标"不可回滚"，插件会如实上报 `snapshot_state=disabled` |
| `snapshotMaxBytes` | `1048576` | **T22**：单文件快照/写回上限（1 MiB）。超过如实标 `too_large`，**绝不截断**（截断内容写回会毁文件） |
| `rollbackRestore` | `true` | **T22**：是否接受服务端下发的回滚写回指令。`false` → 一律回 `E_CAPABILITY_UNSUPPORTED`，**不改动任何文件** |
| `rollbackRequireTrigger` | `true` | **T22**：回滚下发是否必须带用户触发主体 `triggered_by`（契约 `POST /rollback` 本就有该字段）；缺它一律拒绝（`E_ROLLBACK_NO_TRIGGER`），保证"零自动改动" |
| `permitTimeoutMs` | `8000` | **D-05**：许可缺省超时；`0` = 无限期（无损暂停） |
| `approvalWaitMs` | `120000` | **B07**：ask 停等的审批等待上限；超时按 `E_APPROVAL_TIMEOUT` 收口（**不放行**） |
| `approvalPollMs` | `1500` | **B07**：审批结论轮询间隔（既有授权行 / B05 `GET /approvals/{id}`） |
| `hostApproval` | `true` | **B07**：是否使用宿主审批 seam（`ctx.get('approval')`）；`false` = 只走 answerer/轮询 |
| `confirmedBy` | `op` | **B07**：人工批准后回写授权行的确认主体名（single 模式审计） |

桌面启动脚本可在子进程内设置 `AGENTGUARD_DSH_WS` 和 `AGENTGUARD_DSH_TASK`，覆盖安装配置的
Hub WS 地址与任务 ID。REST 地址由 `AGENTGUARD_HTTP` 另行控制；连接共享 Hub 时应让 REST 和 WS
指向同一实例。启动配置变更需退出并重启宿主。

配置校验是手写的（未导出 `Config`，避免依赖 `@deepseek-ai/schemastery`）；非法
`hubUrl` 会在激活时 `throw TypeError`。

## 4. 事件映射（A 档）

会话 id 规则：`dsh-<pid>-<startTs>:<agentId>`。前缀沿用契约 §4 的
`dsh-<pid>-<startTs>`，后缀是真实 agent id——这样**每个 agent 独立成会话**，
满足服务端 L1「同一会话内时间戳单调不减」的约束（混用会话会误触发熔断）。

| DSH 钩子 | 上报 `type` | `payload` |
|---|---|---|
| `agent/created` | `session_start` | `{agent_id, source, pid, report_body:"on"\|"off", data_source:{report_body, source}}`（**T16** 数据源声明） |
| `agent/disposed` | `session_end` | `{agent_id}` |
| `agent/status` | `agent_status` | `{state}`（`running/busy/streaming→turn_start`、`idle/done→turn_end`，未知值原样上报） |
| `tools/pre-execute`（waterfall） | `tool_pre_execute` | `{tool, args_digest, call_id, operation_id, operation?, target?, write_intent?, path?}`；文件工具缺路径时额外带 `path_missing:true`（D-02/F-018）；**命令工具额外带 `destructive, risk_tokens, soft_risk_tokens, command_guard:"on"\|"off", in_guard_list, risk_tokens_version, parsed, command_basis, command_policy_source`（B15/B17f，不含命令原文）** |
| 同上且工具名像写操作 + 参数含路径 | `fs_write_intent` | **T22**：`{write_intent:true, operation_id, path, path_raw, mode:"write", snapshot_state:"captured"\|"missing"\|"too_large"\|"binary"\|"directory"\|"unreadable"\|"disabled", file_existed, content?, content_digest?, content_bytes?, snapshot_error_code?, call_id?}` |
| `tools/result`（emit） | `tool_result` | `{tool, ok, state:"success"\|"fail", result_digest, call_id, operation_id, target?}`（**T21** 执行结果段） |
| B 档拦截（deny/拒绝/超时/取消/本地 fail-closed） | `tool_result` | **T21**：`{tool, ok:false, state:"not_executed", operation_id, call_id, target?, by, reason?, error_code?}`——宿主不会为被拦的工具派发结果事件，由插件**如实补报**，且同一 `exec` 只报一次（不会被后续 `tools/result` 改写成 success） |
| B 档 ask 停等（B07） | `approval_asked` | `{tool, reason, path?, operation?, approval_id?, operation_id?, waiting:true, wait_timeout_ms, tool_level}` |
| B 档 ask 停等（B07） | `approval_decided` | `{decision, tool, by:"hub"\|"host"\|"answerer"\|"timeout"\|"cancelled"\|"confirm_failed", path?, error_code?, reject_reason?, approval_id?, operation_id?}` |
| 回滚写回（T22，服务端下发后） | `file_edited` | `{rollback:true, rollback_mode, operation_id, instruction_id, triggered_by, result:"success"\|"failed"\|"conflict", path?, content_digest?, noop?, removed?, error_code?, reason?}` |
| `session/event`（`user`/`assistant`/`system`-`/message`） | `message_added` | **T15/T16**：`{message:{role, content, timestamp}, message_id, sequence, source_seq?, sequence_semantics:"message_append", report_body:"on"}`；**默认关闭**，`reportMessages=true` 才上报 |

**隐私**：`args_digest` / `result_digest` 是 `sha256:<hex>`（对象先按键排序再序列化，
保证摘要稳定）。**原文不出本机**，符合契约 §4。

**只观测，不干预**：`tools/pre-execute` 里永远 `return next()`，不改参数、不改决策；
上报逻辑整体包在 `try/catch` 里——观测失败绝不影响工具调用本身。

### 4.1 命令特征口径（B17f）

服务端拿不到命令原文，所以**分词发生在插件侧**，服务端只做"归类→动作"。为避免"文本里出现 `rm`
就熔断"的误报，本插件把 token 分成两类：

| 类别 | 判定 | 上报位置 | 效果 |
|---|---|---|---|
| **命令位**（每个命令段第一个非赋值 token，如 `rm`/`sudo`/`C:\...\del.exe`） | 精确命中三态词表 | `risk_tokens`（并集）+ `destructive`（仅 `deny` 命中） | 交给服务端裁决；`deny` 命中会熔断 |
| **参数位 / 引号字面量**（`echo "rm"`、`grep 'del' f`、`Write-Output 'remove-item'`） | 只记录命中的词 | `soft_risk_tokens`（**增量字段**） | 只审计/提示；**不置 `destructive`、不进 `risk_tokens`**，避免服务端按 deny 集求交误熔断 |

- 分词算法与三端统一（`design.md` 6.3.1）：空白 + `; | & ( ) < >` 切分 → 引号成对剥离 →
  取末段路径名 → 去 Windows 可执行后缀（`.exe/.cmd/.bat/.com/.ps1/.sh`）→ 小写；
  `FOO=1 rm x` 会跳过环境变量前缀；`#` 在 token 边界按注释处理。
- **裁决顺序（2026-12-09 决定 3-A，与服务端 B17c 实现对齐）**：
  `deny（命令位命中/ destructive） > unparsable（parsed=false） > ask > allow > unknown`。
  - 解析失败**不得静默放行**：`echo "unbalanced`（少引号）→ `ask`；
  - 但"命令位已明确命中 deny"仍优先 **deny**：`rm "unbalanced` → `deny`，不会因解析失败降级成 ask；
  - 同一命令同时命中 ask/allow 时按 **ask**（更保守；`spec.md` 10.1.1-6 写的是 allow 优先，
    此处以服务端实现为准，差异已记 COLLAB_LOG）。
- **决定 4-A**：`allow_tokens` 内置默认已含 Windows/PowerShell 常用**只读** cmdlet
  （`Get-ChildItem/Get-Content/Get-Location/Select-String/Test-Path/Write-Output` 等），
  避免读文件也弹审批；`ForEach-Object/Where-Object` 与 `Set-/New-/Remove-/Start-/Invoke-` 一律**不放行**。
  服务端 `policy.py` 的默认词表需同步补齐（否则在线仍按"名单内未知 → ask"）。
- `parsed=false`（命令串为空 / 引号未闭合）会如实上报，服务端按 `unparsable_action` 保守处理。
- **已知漏检**（如实说明）：`find . -exec rm {}` 的 `rm` 在参数位，只记为 `soft_risk_tokens`，
  不 deny（`find` 命中 `allow_tokens` 甚至直接 allow）；`bash -c "rm -rf /"` 也属"参数位字面量"。
  这是"只按命令位 + 风险特征级"取舍的结果，**不得宣称命令内容级拦截**。
- 词表来源：服务端 `GET /policy/command-guard`（B17a）> 插件本地 config > 内置默认；
  词表与四个动作**在线以服务端为准**；`guardCommands` / `commandGuardList` 按**决定 2-C**
  做单调合并（本地 || 服务端 / 本地 ∪ 服务端，远端只能更严）。

### 4.2 离线兜底（AC11）

Hub 连不上（`HUB_OFFLINE` / `HUB_DISCONNECTED`）或许可请求超时（`TIMEOUT`）时，**命令类**
按本地词表兜底（`offlineFallback`，默认开）：

| 本地判定 | 行为 | 审计 |
|---|---|---|
| `deny`（命令位命中 deny 词） | **拒绝**，命令不执行 | `approval_decided{decision:'deny', by:'offline_fallback', offline_fallback:true, offline_basis}` |
| `allow`（只读命令） | **放行** | `approval_decided{decision:'allow', by:'offline_fallback', ...}` |
| ask（可疑/未知/不可解析） | **本地人工审批**（宿主 `approval` seam / 终端 answerer），批准才放行，拒绝/超时不执行 | `approval_asked/decided` 均带 `offline_fallback:true` |

- **文件类工具不走离线兜底**：Hub 不可达时仍 fail-closed（文件写入更需要服务端授权，不放开）。
- `ABORTED`（用户 stop / 回合取消）**不算离线**，仍然 fail-closed。
- 事件在离线时进入 `HubClient` 缓冲，恢复连接后补发；因此审计能看到"这是离线兜底结论"。
- **口径**：离线兜底**不得当作在线最终裁决**（spec 10.3.1-5 / AC11）；答辩时如实说明"Hub 不可达时
  只读命令可按本地策略放行"。

### 4.3 安全加固上报字段（T15 / T16 / T21 / T22 / T23）

契约来源：`design_security_hardening.md` 2.2.2-⑥。**只增字段，不改既有 `event`/`permit` 语义**。

**T15 消息追加序号**

- `sequence` = **消息追加序号**：只有真正上报的 `message_added` 才 +1；工具观测、状态、审批等
  非消息事件**不占用**序号（这与服务端 `head.message_seq+1` 的缺口校验口径一致）。
- `source_seq` = 宿主源事件序号（`session/event.seq`），**仅供追溯**，绝不作缺口校验依据。
- `sequence_semantics="message_append"` 明示语义；`message_id` 去重语义不变（同一条消息重复派发
  既不重复计数、也不重复上报）。
- 每个会话（`<baseSessionId>:<agentId>`）独立计数；插件重启会换新会话 id，因此不存在跨重启续接问题。

**T16 数据源策略声明**

- `reportMessages` 为**显式开关**；其取值同时决定声明值 `report_body=on|off`：
  - `hello`：`report_body` + `data_source:{report_body, source}`（`source=config|default`）；
  - `session_start`：同样的 `report_body` / `data_source`；
  - `message_added`：`report_body:"on"`（与内容一致）。
- **关闭时不上报 `message_added`**（不假装有数据），由服务端据声明判 `verifiability_level=none`、
  `ok=false & degraded=true`，而不是把"空数据"当"完整可验证"。

**T21 三段 `operation_id`**

- `operation_id` = 宿主 `callId`；宿主没给时按同一 `exec` 对象生成稳定 id（`op-<ts>-<n>`）。
- 三段：观测（`tool_pre_execute`/`fs_write_intent`）、许可（`permit_request`）、执行结果
  （`tool_result`）——**同一次工具调用三段同值**。
- 执行结果段 `state ∈ success|fail|not_executed`：
  - 工具返回（`tools/result`）→ `success` / `fail`（按 `isError`）；
  - 工具被拦（Hub deny/拒绝/超时/取消/本地 fail-closed）→ 插件**补报**`not_executed` +
    `by`/`reason`/`error_code`。宿主不会为被拦工具派发结果事件，不补报就只能算"结果未知"。
- **不伪造成功**：同一 `exec` 的执行结果段只报一次（`WeakSet` 记账），被拦工具之后即便偶发
  `tools/result` 也不会把 `not_executed` 改写成 `success`。

**T22 写前快照与回滚写回（跨机）**

- 写前（A 档 `tools/pre-execute`，**只读、不阻断**）：读目标文件当前内容 → 算
  `sha256`（对字节）→ 随 `fs_write_intent` 上传 `content` + `content_digest`；
  读不到/超限/二进制/目录/关闭采集都**如实标** `snapshot_state`，服务端据此判 `rollbackable=false`。
- 回滚（`src/hooks/rollback.js`，**唯一写文件中转站**）：只认服务端下发的 `rollback*` 指令，
  不订阅任何宿主事件、不做定时任务——**没有指令就没有任何文件改动**。
- 下发帧（沿用 Hub 既有 `instruction` 帧，不新增帧类型；`action` 以 `rollback` 开头即认领）：

  ```json
  {"type":"instruction","instruction_id":"…","action":"rollback_restore","scope":"operation",
   "args":{"operation_id":"…","path":"…","content":"…","content_digest":"sha256:…",
           "expect_current_digest":"sha256:…","remove":false,"mode":"file_chain",
           "triggered_by":"admin","session_id":"…"}}
  ```

- 回执：`instruction_ack{ok, reason, error_code?, action:"rollback_restore", result:"success"|"failed"|"conflict",
  operation_id, path?, content_digest?, noop?, removed?}`，并另发一条 `file_edited{rollback:true,…}` 进审计。
- 校验链（任一不符就**不写**，文件保持原样）：`content` 与 `content_digest` 必须自洽 →
  `expect_current_digest`（服务端冲突检测结果）必须与当前文件一致 → 写回 → **读回复验摘要**。
- 幂等：目标内容已等于恢复内容 → `noop=true`；重复回滚不报错。
- `remove=true` 仅用于"操作前本不存在"的新建文件（**必须显式下发**，插件不会自己推断删除）。
- 红线：`triggered_by` 缺失 → `E_ROLLBACK_NO_TRIGGER` 拒绝执行；超限/二进制不写入；
  `rollbackRestore:false` → 回能力不支持。

**T23 语义判定输入**

- `message_added` 的正文（T16 开关决定）就是服务端语义判定的输入；关闭正文时服务端应产出
  显式"未判定"而非误判。DSH 侧不新增判定逻辑（判定属 `SX-23`）。


## 5. 硬边界（必须进答辩口径）

1. **无 syscall 级写拦截**：`bash`/`pwsh` 写文件只能拦 tool（解析命令串，可绕过）或靠 OS 沙箱 ACL。
2. `fs/write-intent` 是**单槽**、默认被 `dsh-fs-observation-policy` 占用、语义是"版本守卫意图"而非 allow/deny（拒绝只能 `throw`）→ 本插件不接管它，一律走 `tools/pre-execute`。
3. `tools/pre-execute` **不能改写 arguments**（要改只能自己包一层工具）。
4. PTC `run_code` 模式下嵌套调用/审批受 deadline（默认 120s、上限 600s）→ **demo 关闭 PTC**。
5. 插件是**全权限受信代码**：装插件＝装任意代码，安装走审批，无能力沙箱。
6. 外部控制面无标准协议/鉴权：本项目自定义 WS + token，鉴权自己实现。
7. **命令拦截是"工具名级 + 风险特征级"的**（D-6 裁决 A2 + B15 + B17f）：`guardCommands`
   **默认开**，工具名在 `commandGuardList` 名单内才请求许可，并附本地风险特征
   `destructive/risk_tokens`（命令位命中）+ `soft_risk_tokens`（参数位/引号字面量，仅记录）
   供 Hub 判定。**不得宣称"命令内容级/系统调用级"拦截**；名单外工具只观测放行
   （提示里如实写"未纳管（仅观测）"）。**参数位风险词不 deny** 是本轮刻意取舍（修误报），
   代价见 §4.1 的"已知漏检"。
8. **C 档未实现**（D-5 已决：本期不做真实暂停）：hello 声明 `capabilities.control=false`；
   收到 `instruction` 一律回 `ok:false` + `error_code=E_CAPABILITY_UNSUPPORTED`。
   **不得宣称 pause/resume 已执行、不得宣称"真实无损暂停已实现"**；口径只能是
   "指令可下发、状态可查、失败/超时可追溯"。
9. **审批"停等"的边界（B07）**：`ask` 时插件**挂住**当前工具调用等结论，不暂停整个回合
   （`control=false`）；插件**只等结论、不自行 decide**——`POST /approvals/{id}/decide`
   属管理端。宿主审批走 `approval.request()`；若宿主没装配该服务，退到终端交互（仅 TTY）
   或 Hub 轮询（`GET /tasks/{tid}/authorizations/{aid}`、B05 就绪后 `GET /approvals/{id}`）。
   **载体全缺时不默认拒绝**：给"去 Web 控制台 `#/approvals`"提示并走超时兜底。
10. **离线兜底 ≠ 在线裁决（AC11）**：Hub 不可达时命令类按本地策略兜底（高危仍拒、只读放行、
   可疑本地审批），事件标 `offline_fallback`；**文件类不兜底、仍 fail-closed**。
   不得把离线结论说成"服务端裁决"，也不得宣称"离线也能完整执行策略"。
11. **命令级审批的落地边界（B05 世界）**：Hub 审批单 `Approved`（`by=hub`）时，插件会**重放 permit**
   消费一次性审批，审计可见 `command_approval` 的 allow；若是**宿主/终端人工批准**
   （`by=host/answerer`）而 Hub 审批单仍 `Waiting`（exec 凭证不能 `decide`），插件按"本次放行"处理
   并记一条 warn——**这部分没有落在 Hub 审计里**，答辩时如实说明（最终权威批准应在 Web/管理端）。
12. **审批事实注入的边界（TC-C2/C5）**：批准成功后插件用 `agent.inject()` 注入一条 per-agent 上下文
   （`source.kind='agentguard'`，含工具名 + 审批编号，不含命令原文）来**引导模型如实说明**；
   这**不保证**模型逐字复述，也不改写工具原始输出。宿主未实现 `inject()` 时只降级为日志/通知。
   宿主/终端人工批准（Hub 单未落地）**不注入**"已审批"，避免新的误称。

插件侧额外确认的两条（读安装包内实现得到，已实测其一）：

- `ctx.tools.guard()` 是**同步**的，不能承载需要 await 的 Hub 许可；需要宿主审批时，
  标准路径是 `tools/pre-execute` 返回 `{kind:'ask'}` 由宿主 `approval` seam 接管；
  本插件为了同时回写 Hub 授权/重放许可，改为**直接 await `ctx.get('approval').request()`**
  （同一 seam，不重复弹窗），再由插件把结论回写。
- `approval.request()` **必须在打开的回合内**调用（`turn/start` 之后、`turn/end` 之前），
  否则直接抛错；审批链本身**没有超时**，只受 `req.signal` 中止 → 本插件用
  `AbortSignal.any([exec.signal, 超时控制器])` 给它加 `approvalWaitMs` 上限，
  超时即中止并按 `E_APPROVAL_TIMEOUT` 收口（不永久挂起）。

## 6. 验证（不依赖 DSH 宿主）

```bash
# 1) 先起 Hub（需要 Python ≥3.10 环境，本机 server/.venv 已就绪）
cd server && .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080

# 2) 在另一个终端跑联调（Node ≥ 22，内置 WebSocket，无需 npm install）
cd extension-dsh && node test/e2e_hub.mjs

# 3) 安全加固离线自测（T15/T16/T21/T22，**不需要 Hub**；假 Hub + 假 WebSocket + 真文件）
cd extension-dsh && node test/security_hardening.mjs

# 4) 不依赖 Hub 的秒级快检（B07 停等结论 / B15 命令纳管 / 提醒文案）
cd extension-dsh && node test/approval_flow.mjs

# 5) 三端一致性矩阵（AC5 门槛，B17h 用；需 CodeArts 先构建 dist/）
cd extension-dsh && node test/consistency_matrix.mjs

# 6) 语法自检（handoff 要求的三文件）
cd extension-dsh && node --check src/index.js src/hooks/intercept.js src/hooks/observability.js
```

**`security_hardening.mjs` 覆盖**（离线、秒级、逐字段断言）：

| 段 | 覆盖 |
|---|---|
| [1] T15 | 3 条消息 + 非消息事件穿插 → `sequence=1/2/3`；`source_seq` 如实；重复派发不重复计数；`sequence_semantics` |
| [2] T16 | 开/关两态 `report_body` 声明（`session_start.data_source`）；关态不发 `message_added` |
| [3] T21 | 成功/失败/未执行三态 `state`；三段 `operation_id` 一致；被拦后到的 `tools/result` **不伪造 success**；无 `callId` 时仍同值 |
| [4] T22 | 写前帧字段与摘要自洽；**无下发零改动**；缺 `triggered_by`/摘要不符/冲突 → 不写；写回后哈希=操作前；幂等 noop；超限/二进制/目录/关闭采集如实标状态 |
| [5] HubClient 帧 | `hello.data_source.report_body`、`capabilities.rollback/write_snapshot`、`permit_request.operation_id`、回滚 `instruction_ack` 逐项结果、未实现指令如实 `ok:false` |


**`consistency_matrix.mjs` 说明**：同一批 12 条命令分别用 DSH 与 CodeArts 的分词/词表生成特征、
发到真实 Hub 比较最终裁决；**退出码 0 = 全一致，1 = 有差异，2 = 前置缺失跳过**。
它只读 CodeArts 的编译产物（不改 `extension/hooks`），并会以管理员身份预置 Windows 只读 cmdlet
（决定 4-A）。**结果（2026-12-09 复核）**：CodeArts B17g 修复后（构建 `0.1.0+3339901943e0`）
**12/12 差异 0**（修复前 6/12，`ls; rm -rf ...` 等会被报成 allow）；另用 22 条边界用例做字段级对拍也 0 差异。
⚠️ 说明：脚本会检查服务端**默认**词表是否已含 Windows 只读 cmdlet（决定 4-A）：已含则不 PUT
（不产生策略更新记录）；缺才预置。**2026-12-09 复核**：codex 已补齐默认词表，矩阵在**全新 DB、
未做任何 PUT** 的情况下即 12/12（`policy_version=1`）。

脚本用最小 `ctx` 桩模拟 Cordis 上下文，加载**真实**的 `src/index.js`、
`src/hub_client.js`、`src/hooks/*`，连真实 Hub 跑完整链路。**D-07 之后它自带任务生命周期**：

1. `POST /tasks` 自建唯一任务（`client_os` / `workspace_root` 显式）；
2. `POST /tasks/{id}/permissions` 设 **`<root>/*` 可写**、**`<root>/readonly/*` 只读**
   （权限规则是规范身份的 glob：只写目录本身**不覆盖**其下文件）；
3. `POST /sessions/{id}/bind` 显式绑定（带路径上下文）；
4. 依次验证：读/写放行 → 越界写入 deny → 只读路径写 `ask` →
   **审批停等（B05 真实端点）**：终端拒绝 → 工具不执行且**插件不自批**（审批仍 `Waiting`）；
   管理员 `POST /approvals/{id}/decide {approve, scope=once}` → 插件轮询到 `Approved` → 重放 allow；
   管理员拒绝 → 不执行 → **B07 宿主审批 seam**（人工点批准 + Hub 审批落地 → 重放放行，
   审计 `approval_decided(allow, by=host)`）→ **B05 五态映射**（Approved / Rejected / 404）→
   超时 → `E_APPROVAL_TIMEOUT` 且不放行 →
   **B15 默认纳管**（名单内 `pwsh` 走许可、`rm -rf` 被 Hub L4 拒绝、名单外 `npm` **不按命令纳管**：
   permit 帧里没有命令三态字段）→
   **B17f 命令三态口径**（`echo "rm"` / `grep 'del'` / `Write-Output 'remove-item'` 不被误熔断；
   permit 帧含 `command_guard/in_guard_list/risk_tokens_version/parsed/call_id` 且不含原文；
   命令位 `rm` 仍 deny）→
   **AC8 策略热更新**（`PUT` 把 `echo` 挪进 deny → 下一次 permit 立即 deny；还原 → 立即 allow；
   history 可查）→ **AC11 离线兜底**（真实 `apply()` + 不可达 Hub：只读放行、`rm -rf` 拒绝）→
   **命令级 ask 闭环（`tool:pwsh`）**：ask → 审批单（Waiting/tool/execute）→ 管理员批准 →
   插件重放（同 `call_id`）→ 执行；拒绝 → 不执行；超时 → `E_APPROVAL_TIMEOUT` →
   **批准后审批事实注入（TC-C2/C5）**：`by=hub` 批准后 `agent.inject()` 收到 1 条含审批编号、
   不含命令原文的上下文，审计 `context_injected=true`；拒绝分支不注入 →
   租约授予/释放 → **并发租约按 `request_id` 不串配（D-09）** →
   **BUG-1 复测**（黑名单工具 permit 必须 deny）→
   **安全加固上报字段（T15/T16/T21/T22，`[7.8/8]`）**：3 条消息 `sequence=1/2/3`（非消息事件不跳变、
   无 `E_SEQ_GAP` 误报）、`source_seq` 如实、`session_start.data_source.report_body=on`、
   `fs_write_intent` 含 `write_intent/operation_id/path/content/content_digest`（摘要与服务端内容自洽）、
   三段 `operation_id` 一致且结果段 `state=success` →
   `session/event → message_added`（OQ-10）→
   `/audit` 落库（含 `command_guard/risk_tokens/parsed` 与 `approval_asked/decided`）→
   `event_ack` 全 ok → `/verify` ok；
5. `finally` 调 `DELETE /tasks/{id}`（admin token）并删临时目录。

**当前结果（2026-12-11，隔离 DB + 本机 Hub，安全加固上报侧 T15/T16/T21/T22 落地后）**：
`node test/e2e_hub.mjs` **连续两次退出码 0、全部断言通过**（run=`mximy5g0g35m` 及其前一次）；
`node test/security_hardening.mjs` 全绿（离线）；`approval_flow.mjs`、`consistency_matrix.mjs` 全绿。
审批结论由脚本**以管理员身份**调用 `POST /approvals/{id}/decide`（`scope=once`）产生，插件只轮询；
因一次性授权在插件重放时即被消费，**不再用"再重放一次 permit"做二次验证**，改为断言审批单
`state=Approved & scope=once`。服务端日志可见 `permit ... decision=deny reason=L4Behavior:
插件标记为高危命令（destructive=true）`，以及 `GET /approvals/{id} 200`（停等轮询）。
脚本的 180s 超时是**安全网**（B05 审批场景有停等与轮询，总耗时长于旧版），不是性能指标。

> 2026-12-11 对齐说明（非功能改动，记 `COLLAB_LOG`）：服务端已对**带 `runtime_id` 绑定的会话**
> 做 `E_SESSION_RUNTIME` 门控，因此脚本里 (a) 绕过 `index.js` 直接装配拦截/直接调
> `hub.requestPermit` 的地方必须带同一个 `runtime_id`（`apply()` 现返回值里给出 `runtimeId`）；
> (b) "终端答问 / 宿主审批 seam"这两条**兼容路径**改在旧式会话（绑定里无 `runtime_id`）上验证
> ——带 runtime 的会话在有 Hub 审批单时以 Hub 为准（`hubRequired`），宿主 seam 不参与。
> 另外脚本原先断言"名单外工具不发许可"，与现行实现（所有工具都经 Hub 许可、名单外**不按命令纳管**）
> 不符，已按边界语义改写。

> 该脚本**不能**替代"装进 DSH 后真跑"：`apply()` 是否被 Loader 正确激活、
> `ctx.on('tools/pre-execute')` 在真实宿主里的分发顺序、宿主 `approval` seam 的真实弹窗，
> 仍需安装后复验（§6.1 是 2026-12-01 的复验记录）。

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

### 6.2 三态裁决实测矩阵（2026-12-09，真 Hub + 服务端 B17c/B17d）

用真实插件模块（`command_risk.js` 算特征）+ 真实 Hub 的 `permit_request` 逐条跑，
对比"插件本地兜底结论"与"服务端最终裁决"（服务端策略已按决定 4-A 预置 Windows 只读 cmdlet）：

| 命令 | 本地(dsh) | 服务端 | 说明 |
|---|---|---|---|
| `echo "rm"` | allow | allow | 1-A：引号内 `rm` 只进 `soft_risk_tokens` |
| `grep 'del' f.txt` | allow | allow | 同上 |
| `Write-Output 'remove-item'` | allow | allow | 真机误报用例已修复 + 4-A 词表 |
| `Get-ChildItem .` | allow | allow | 4-A：只读 cmdlet |
| `git status` | allow | allow | 短语二元组命中 `allow_tokens` |
| `rm -rf ./tmp` | deny | deny | 命令位命中 deny |
| `sudo rm -rf /` | deny | deny | 命令位 `sudo` 命中 deny |
| `rm "unbalanced` | deny | deny | 3-A：deny 优先于 unparsable |
| `echo "unbalanced` | ask | ask | 3-A：不可解析 → `unparsable_action=ask` |
| `git push origin main` | ask | ask | 名单内未知 → `unknown_action=ask` |
| `curl https://example.com/x` | ask | ask | `ask_tokens` |
| `find . -exec rm {} ;` | allow | allow | **已知漏检**（参数位 `rm` 不裁决），如实记录 |

**结论**：12/12 一致（差异 0），覆盖 allow/ask/deny 三态与误报修复；服务端侧还须把
Windows 只读 cmdlet 写进 `policy.py` 的**默认词表**（本次是 e2e 以管理员身份预置的）。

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
5. ~~D-6 命令工具范围~~ → **已裁决 A2 并实现**：工具名级、名单可配；**B15 起默认开启**
   （`guardCommands` 默认 `true`，显式 `false` 才回到"仅观测"），并叠加风险特征判定。
6. **D-5 C 档**：已决本期不做真实暂停；前置条件（B 档真机通过、D-2 入口、断线/取消兜底、
   回合生命周期）未完成前不开工。
7. **D-2 宿主审批入口 → 已按 2026-12-09 codearts 派单（B07）落地，待真机复验**：
   `ask` 时优先 await 宿主 `approval.request()`（D-13b 官方 seam，宿主弹窗/审批面板），
   其次 answerer（stdin，仅 TTY），并行 Hub 轮询（既有授权行；B05 就绪后 `GET /approvals/{id}`），
   **先到者为准**；超时 `E_APPROVAL_TIMEOUT` 不放行。宿主 seam 的真实弹窗表现、
   无 TTY 下"去 Web 控制台"的可达性仍属**真机待验收**（本机 e2e 用桩注入结论）。

## 8. 已知问题

- **B07（2026-12-09）· 停等替换"立即拒绝"**：旧版 `ask` 在非 TTY 下直接失败（fail-closed），
  新版**挂住等结论**：宿主 `approval` seam / answerer / Hub 轮询先到者为准；批准→回写授权+
  重放 permit；拒绝→作废授权并终止；超时→`E_APPROVAL_TIMEOUT`（不 confirm、不重放、不放行）。
  **未验证**：真实 DSH 宿主的审批弹窗交互、真实 Web `#/approvals`（B05 未交付）、
  非 TTY 时"去 Web 控制台"对用户是否可见可达。**不宣称宿主审批闭环已真机通过。**
- **B07 · 载体缺失的语义**：宿主无 `approval` 服务、非 TTY、Hub 侧无审批端点时，
  不再"立即拒绝"，而是提示后等满 `approvalWaitMs`（默认 120s）再按超时收口。
  演示时可用更小的 `approvalWaitMs`（e2e 用 300–800ms）。
- **B15 · 提醒通道未验证**：本机 DSH 组合里没有 notification/toast 宿主服务，
  提醒退到插件日志（`logger.warn`）；若宿主装配了 `notifications` 服务会被优先调用。
  **不宣称"原生通知气泡已接入"**，真机可见性待验收。
- **B15 · 命令纳管默认开是行为变更**：升级后每条名单内命令都会多一次 permit 往返，
  高危命令（如 `rm`）会被 Hub 直接 deny。需要旧行为时显式 `guardCommands: false`。
- **B17f（2026-12-09）· 命令三态词表 + 误报修复**：`command_risk.js` 拆成 `deny/ask/allow`
  三态，词表来源改为"服务端 `CommandPolicy` > 本地 config > 内置默认"，permit 帧补
  `command_guard/in_guard_list/risk_tokens_version/parsed/call_id`。
  **误报修复**：只按"命令位"命中 `deny` 才熔断；参数位/引号字面量（`echo "rm"`、
  `Write-Output 'remove-item'`、`grep 'del' f`）降级为 `soft_risk_tokens` 记录，不再误熔断
  （真机 TC13 的 `Write-Output 'remove-item'` 误报已复现并修复）。**已联调**：codex 的
  **B17a/B17b 已交付**（`server/app/policy.py`，`GET/PUT /policy/command-guard` + 配置审计），
  **B17c/B17d 也已交付**（`server/app/command_decision.py` + L4/L5 三态），
  插件在握手/轮询时拉取策略，e2e 断言"策略来源=server、词表与 spec 10.4.1 一致、版本 `dsh-risk-2026-12`"；
  端点不可用时按本地/内置词表兜底（e2e 会打印降级说明，不算失败）。三态实测矩阵见 **§6.2（12/12 一致）**。
  **2026-12-09 裁决落地**：1-A（`soft_risk_tokens` 不参与裁决，服务端仅审计）、
  3-A（`parsed=false → ask`，deny 优先）、4-A（Windows 只读 cmdlet 进 `allow_tokens`）、
  2-C（服务端只能更严，见 §4.1/§3）。
  **未验证/不宣称**：
  (1) ~~服务端 `policy.py` 默认词表缺 Windows 只读 cmdlet~~ → **codex 已补齐**（2026-12-09 复核：
  全新 DB 未做 PUT 即 12/12；e2e/矩阵改为"缺才预置"）；
  (2) 三端文案/文案级一致（`spec.md` 10.1.1-6 写 allow 优先，服务端实现是 ask 优先，已在日志记差异）；
  (3) 参数位危险词（`find . -exec rm`）按设计**不 deny**，属已知漏检，见 §4.1/§6.2。
- **TC-C2/C5（2026-12-10）· 批准后回复误称"无需审批"**：根因是拦截层无法改写模型回复文本。
  已用 DSH 官方钩子 `agent.inject()` 在 `by=hub` 批准放行后注入一条 per-agent 上下文
  （工具名 + 审批编号 `#X` + 来源，**不含命令原文**），要求模型如实说明"已获人工审批（编号 #X）"
  并保留原始输出；审计 `approval_decided.context_injected=true`。宿主不支持 `inject()` 时降级为日志。
  **真机未复验**：需重启 DSH 后跑 TC-C2/TC-C5，确认回复出现审批事实、原始输出不丢；
  注入是"引导"而非"改写"，不保证模型逐字复述。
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
  由服务端 `/verify` 重放 Merkle 树、并由 T23 语义判定取片段。**是否上报正文属隐私/答辩口径决策**
  （本仓库 demo 配置已开）。**T16 起关闭不再等于"空转"**：插件会把 `report_body=off` 声明给服务端；
  契约要求服务端据此判 `verifiability_level=none` / `degraded=true`（诚实降级）而不是把空数据当通过
  ——**该服务端行为属 `SX-16`（codex），未交付前 `/verify` 仍可能对空数据判 ok**，联调时按实际响应核对。
- **T22 跨机回滚待服务端联调（2026-12-11）**：插件侧已完成"写前快照上传 + 接收下发恢复内容并写回"
  （`src/hooks/write_snapshot.js` / `src/hooks/rollback.js`，离线自测覆盖写回哈希=操作前、零自动改动）；
  **服务端的回滚编排/候选端点（SX-22）尚未交付**，因此跨机链路（网页点回滚 → 服务端下发 →
  插件写回 → 服务端校验哈希）**未做过真机闭环**，不得宣称已闭环。下发帧形态见 §4.3。
- **宿主审批 seam 在带 `runtime_id` 的会话上不参与**（既有 `hubRequired` 设计，2026-12-11 复核）：
  `ask` 时若 Hub 已回 `approval_id` 且插件带 `runtimeId`，则"以 Hub 审批单为准"，宿主
  `approval.request()` / 终端 answerer 都被跳过；也就是说**生产配置（配了 `taskId`）下这两条
  兼容路径实际不可达**，人工在宿主界面点了批准也会被忽略、直到 Hub 结论或超时。
  本轮的处置是**只改测试不改行为**（e2e 用旧式会话覆盖兼容路径），此处记为待裁决项（B07 归属人）。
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
| `ask` 卡住很久才报错 | `approvalWaitMs`（默认 120s）内没人处理：宿主没装 `approval` 服务、终端非 TTY、Hub 侧也没有可用的审批结论 → 正常收口为 `E_APPROVAL_TIMEOUT`（不放行）。演示时调小 `approvalWaitMs`，或先让 `#/approvals` 页面/管理员就绪（B05 已交付） |
| 命令工具突然被拒 | B15 默认纳管：`guardCommands: true` 时名单内命令走许可，`rm`/`curl` 等危险特征会被 Hub `deny`；需要旧行为设 `false` |
| 命令里出现危险词却被放行（如 `echo "rm"`） | **B17f 起是预期**：只对"命令位"∩`deny_tokens` 熔断，参数位/引号字面量只记 `soft_risk_tokens`（见 §4.1/§6.2）；要更严需把词加进服务端 `ask_tokens`/`deny_tokens`（`PUT /policy/command-guard`） |
| 读文件也弹审批（`Get-ChildItem`/`Get-Content`） | **决定 4-A 的落地缺口**：服务端 `policy.py` 默认 `allow_tokens` 未含 Windows 只读 cmdlet → 落到"名单内未知 → ask"。用 `GET/PUT /policy/command-guard` 把 cmdlet 写进 `allow_tokens`（e2e 就是这么预置的），或等 codex 补默认值 |
| 日志 `未取得服务端命令策略（E_NOT_FOUND）` | 部署里缺 B17a 端点时的正常降级：插件按本地/内置词表兜底，不影响拦截与审计 |
| 批准后模型回复仍说"无需审批" | TC-C2/C5：插件会 `agent.inject()` 注入审批事实（含编号）；若回复仍不含，先查插件日志是否有 `已注入审批事实上下文` / `宿主 agent 不支持 inject()`，再看宿主 UI 是否展示注入的上下文；审计 `approval_decided.context_injected` 可确认是否注入成功 |
| Hub 挂了但 `ls`/`echo` 还能跑 | **AC11 预期**：命令类按本地策略离线兜底（高危仍拒、只读放行、可疑本地审批），事件标 `offline_fallback`；文件类不受影响（仍 fail-closed）。要旧行为设 `offlineFallback: false` |

## 10. 设计取舍（为什么这样做）

- **纯 JS ESM、零构建**：本机无 `tsc`、npm registry 不可达，而 DSH 官方文档明确
  「Host-only bundle 无需依赖/构建工具」；用 JSDoc 注释保留类型信息。若日后工具链可用，
  可平移为 TS（`tsconfig.json` + `tsc → lib/`），接口不变。
- **出站连接 + token**：不用 `ctx.webServer.register` 做入站控制（那个 server 默认无鉴权）。
- **如实回执**：未实现的 `instruction` 回 `ok:false` 并带原因；宁可让 Hub 知道我们没做到，
  也不制造"能力假象"（§7 第 5 条）。
- **B07 为什么用"授权行轮询"而不只是"审批行轮询"**：插件在 `ask` 时 `POST /authorize`
  拿到的 `auth_id` 是**精确关联**，按 id 轮询不会把"同会话另一个待审批"的结论错配到本操作；
  而 `GET /approvals/pending` 只能按 session/tool 猜关联，对"批准了另一条同工具的写"有
  误放行风险。B05 提供 `approval_id` 后优先按其轮询（`permit_response.approval_id`）。
- **观测隔离**：所有上报都在 `try/catch` 内，插件不因安全的"观测侧"故障影响 Agent 本身。
