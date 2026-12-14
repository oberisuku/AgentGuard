"""Hub：WebSocket 服务端（`/ws/agent`），供各 Agent 的插件**出站**连接。

为什么由插件出站连 Hub，而不是 Hub 连插件：
  DSH 自带的 webServer（127.0.0.1:19387）本身无鉴权。让插件主动连我们、由我们
  校验 token，更安全、且不依赖对方开入站端口。

协议（详见 docs/handoff/DSH_PLUGIN_HANDOFF.md §5）：
  上行：hello / event / permit_request / lease_request / lease_release / heartbeat / instruction_ack
  下行：hello_ack / permit_response / lease_result / instruction
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import OrderedDict
from typing import Any, Awaitable, Callable

from fastapi import WebSocket, WebSocketDisconnect

from .auth import Principal, allow_message_body
from .lease import LeasePathError, LeaseStore, canonical_lease_key
from .pathutil import PathError, resolve_path_context, canonicalize
from .models import AgentSource, Event, EventType
from .command_decision import COMMAND_TOOLS
from .permission import PermissionService

# 事件处理回调：由 main.process_event 注入，避免 hub 反向依赖 main（循环导入）。
EventHandler = Callable[[Event], Awaitable[dict]]


def _to_agent(name: str) -> AgentSource:
    try:
        return AgentSource(name)
    except ValueError:
        return AgentSource.UNKNOWN


class HubManager:
    def __init__(self, token: str, event_handler: EventHandler, lease: LeaseStore,
                 principal_resolver=None, instruction_store=None):
        self.token = token
        self.event_handler = event_handler
        self.lease = lease
        # F-011：指令状态机存储（可选；测试可注入 fake store）。
        self.instruction_store = instruction_store
        # F-003：可选的主体解析器。single 模式下旧 token 仍可由 resolver 识别；
        # split 模式下 exec token 也能握手，由 principal 决定后续作用域。
        self.principal_resolver = principal_resolver
        self.conn_principal: dict[str, Principal | None] = {}
        # demo：每个 agent 只保留最近一条连接（同一 Agent 多会话暂不区分）
        self.conns: dict[str, WebSocket] = {}
        # M1a：hello / permit 帧上报的路径上下文（client_os / workspace_root / host）。
        # permit 帧优先，缺失时用 hello 的声明兜底，避免每条请求重复上报。
        self.conn_ctx: dict[str, dict] = {}
        # F-011 / M4：hello 声明的能力；服务端发指令前据此判断能否真正执行。
        self.conn_caps: dict[str, dict] = {}
        self.conn_diagnostics: dict[str, dict] = {}
        self.connection_ids: dict[WebSocket, str] = {}
        self.rollback_waiters: dict[str, tuple[WebSocket, asyncio.Future]] = {}
        self.rollback_reports: OrderedDict[str, tuple[str, str, str, str]] = OrderedDict()
        self.resource_resolver = None
        self.file_grants: dict[str, dict] = {}
        self.file_resources: OrderedDict[tuple, dict] = OrderedDict()

    async def handle(self, websocket: WebSocket) -> None:
        """WebSocket 端点。先校验 query token，再等 hello 握手。"""
        await websocket.accept()
        token = websocket.query_params.get("token")
        principal = None
        if self.principal_resolver is not None:
            principal = self.principal_resolver(token)
        # 单 token 兼容：resolver 未识别时仍按旧 token 比对；
        # resolver 识别成功（split 的 exec/admin）则放行。
        if principal is None and (self.principal_resolver is not None or token != self.token):
            await websocket.close(code=4401)  # 认证失败
            return
        try:
            first = await websocket.receive_json()
        except Exception:
            await websocket.close(code=4400)  # 首帧非法
            return
        if first.get("type") != "hello":
            await websocket.close(code=4400)
            return

        agent = first.get("agent", "unknown")
        self.connection_ids[websocket] = uuid.uuid4().hex
        self.conns[agent] = websocket
        self.conn_principal[agent] = principal
        # 记录 hello 声明的路径上下文；缺 client_os 时在 hello_ack 里提示升级。
        connection_path = {
            "client_os": first.get("client_os"),
            "workspace_root": first.get("workspace_root"),
            "host": first.get("host"),
        }
        self.conn_ctx[agent] = connection_path
        # M4：能力声明是契约，不是礼貌用语；服务端据此决定发不发控制指令。
        self.conn_caps[agent] = first.get("capabilities") or {}
        self.conn_diagnostics[agent] = {
            "plugin_version": first.get("plugin_version"), "connected_at": time.time(),
            "session_ids": {},
        }
        try:
            await websocket.send_json({
                "type": "hello_ack", "ok": True, "hub_version": "0.1.0", "policy": "fail-closed",
                "report_body_allowed": allow_message_body.get(),
                "resource_identity_supported": self.resource_resolver is not None,
                "required_fields": [] if first.get("client_os") else ["client_os"],
            })
            while True:
                msg = await websocket.receive_json()
                await self._dispatch(agent, websocket, msg, principal=principal,
                                     connection_path=connection_path)
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            self._unregister(agent, websocket)

    def _unregister(self, agent: str, websocket: WebSocket) -> None:
        """断开清理：仅当当前登记连接即本实例时才清理（旧连接不删新连接，修复③）。"""
        connection_id = self.connection_ids.pop(websocket, None)
        self.file_grants = {key: value for key, value in self.file_grants.items()
                            if value['connection_id'] != connection_id}
        self.file_resources = OrderedDict((key, value) for key, value in self.file_resources.items()
                                          if key[0] != connection_id)
        if self.conns.get(agent) is websocket:
            self.conns.pop(agent, None)
            self.conn_principal.pop(agent, None)
            self.conn_ctx.pop(agent, None)
            self.conn_caps.pop(agent, None)
            self.conn_diagnostics.pop(agent, None)

    def connected_agents(self) -> list[dict]:
        return [
            {"agent": agent, **self.conn_ctx.get(agent, {}),
             "capabilities": self.conn_caps.get(agent, {}),
             "plugin_version": data["plugin_version"],
             "connected_at": data["connected_at"],
             "session_ids": list(data["session_ids"])}
            for agent, data in self.conn_diagnostics.items()
        ]

    def _note_session(self, agent: str, ws: WebSocket, session_id: object) -> None:
        if (self.conns.get(agent) is not ws or not isinstance(session_id, str)
                or not session_id or agent not in self.conn_diagnostics):
            return
        recent = self.conn_diagnostics[agent]["session_ids"]
        recent.pop(session_id, None)
        recent[session_id] = None
        if len(recent) > 32:
            del recent[next(iter(recent))]

    async def check_file_lease(self, ws, path, mode, session_id, *, lease_id,
                               operation_id=None, context=None):
        if not isinstance(path, str) or not path.strip() or mode not in ('read', 'write'):
            raise LeasePathError('E_FILE_LEASE_REQUIRED')
        proof = self.file_grants.get(lease_id) if isinstance(lease_id, str) else None
        connection_id = self.connection_ids.get(ws)
        if not proof or proof['connection_id'] != connection_id or proof['session_id'] != session_id:
            raise LeasePathError('E_FILE_LEASE_REQUIRED')
        ctx = context or proof['context']
        target = canonicalize(path, ctx)
        if (target.error_code or target.unresolved or target.identity != proof['local_identity']
                or not self.lease.owns(lease_id, proof['key'], connection_id, mode)):
            raise LeasePathError('E_FILE_LEASE_REQUIRED')
        if operation_id is not None:
            if (not proof['per_call'] or not isinstance(operation_id, str) or not operation_id
                    or len(operation_id) > 256 or proof.get('operation_id') not in (None, operation_id)):
                raise LeasePathError('E_FILE_LEASE_REQUIRED')
            proof['operation_id'] = operation_id
        if self.resource_resolver is not None:
            key = await self.resource_resolver(proof['resource'], path, proof['context'], {
                'type': 'lease_validate', 'session_id': session_id, 'mode': mode})
            if key != proof['key']:
                raise LeasePathError('E_RESOURCE_PATH_CHANGED')
        if not self.lease.owns(lease_id, proof['key'], connection_id, mode):
            raise LeasePathError('E_FILE_LEASE_REQUIRED')
        return proof

    async def _dispatch(self, agent: str, ws: WebSocket, msg: dict[str, Any], *,
                        principal: Principal | None = None,
                        connection_path: dict[str, Any] | None = None) -> None:
        t = msg.get("type")
        if t == "event":
            # F-015：非法帧只回 event_ack 失败，不关闭连接；合法帧处理完必回执。
            try:
                ev = Event(**msg["event"])
                if ev.agent == _to_agent(agent):
                    ev._connection_id = self.connection_ids.get(ws)
                ev._principal = principal if connection_path is not None else self.conn_principal.get(agent)
                if ev.type == EventType.FILE_EDITED and ev.payload.get("rollback") is True:
                    instruction_id = ev.payload.get("instruction_id")
                    report = self.rollback_reports.get(instruction_id) if isinstance(instruction_id, str) else None
                    if report and report[:3] == (ev._connection_id, ev.session_id, ev.payload.get("operation_id")):
                        self.rollback_reports.pop(instruction_id)
                        ev.type = EventType.ROLLBACK_RESULT
                        ev.payload["path"] = report[3]
                self._note_session(agent, ws, ev.session_id)
                result = await self.event_handler(ev)
            except Exception as e:  # noqa: BLE001
                await ws.send_json({
                    "type": "event_ack",
                    "event_id": msg.get("event_id"),
                    "ok": False,
                    "error_code": "E_EVENT_INVALID",
                    "reason": str(e)[:200],
                })
            else:
                # 命中熔断：主动下发 pause 指令（插件据此在动作边界暂停）
                if result.get("action") == "freeze":
                    await self._send_instruction(
                        ws, "pause", "turn", {"reason": result.get("reason", "")})
                await ws.send_json({
                    "type": "event_ack",
                    "event_id": msg.get("event_id"),
                    "ok": True,
                    "verdict": result.get("verdict"),
                    "reason": result.get("reason", ""),
                })

        elif t == "permit_request":
            # B 档许可：把许可请求当作 TOOL_PRE_EXECUTE 事件过规则引擎。
            # 关键：任何异常都必须回 permit_response，否则插件永久 await、会话卡死。
            metadata = {}
            try:
                raw_tool = msg.get("tool", "")
                tool = (raw_tool if isinstance(raw_tool, str)
                        else str(raw_tool.get("name") or raw_tool.get("tool") or "")
                        if isinstance(raw_tool, dict) else str(raw_tool))
                payload = {"tool": tool, "path": msg.get("path", "")}
                # M1a：permit 帧优先，缺失时用同一连接的 hello 声明兜底。
                # 两者都没有时 client_os=None，严格模式会拒绝（不默认 posix）。
                base = connection_path if connection_path is not None else self.conn_ctx.get(agent, {})
                client_os = msg.get("client_os") or base.get("client_os")
                workspace_root = msg.get("workspace_root") or base.get("workspace_root")
                payload["client_os"] = client_os
                payload["workspace_root"] = workspace_root
                # B 档许可走新协议：显式要求严格路径上下文，不得回退 posix。
                payload["strict_context"] = True
                runtime_id = msg.get('runtime_id')
                if isinstance(runtime_id, str) and len(runtime_id) <= 128:
                    payload['runtime_id'] = runtime_id
                if "destructive" in msg:
                    payload["destructive"] = msg["destructive"]
                if msg.get("command_purpose") == "test":
                    payload["command_purpose"] = "test"
                if "risk_tokens" in msg:
                    payload["risk_tokens"] = msg["risk_tokens"]
                soft_tokens = msg.get("soft_risk_tokens")
                if isinstance(soft_tokens, list):
                    payload["soft_risk_tokens"] = soft_tokens[:64]
                if msg.get('command_guard') in ('on', 'off'):
                    payload['command_guard'] = msg['command_guard']
                for flag in ('in_guard_list', 'parsed'):
                    if isinstance(msg.get(flag), bool):
                        payload[flag] = msg[flag]
                for key in ('request_digest', 'args_digest'):
                    value = msg.get(key)
                    if (isinstance(value, str) and len(value) == 64
                            and all(ch in '0123456789abcdefABCDEF' for ch in value)):
                        payload[key] = value.lower()
                risk_version = msg.get('risk_tokens_version')
                if isinstance(risk_version, str) and 0 < len(risk_version) <= 128:
                    payload['risk_tokens_version'] = risk_version
                call_id = msg.get("call_id")
                if isinstance(call_id, str) and 0 < len(call_id) <= 256:
                    payload["call_id"] = call_id
                operation_id = msg.get("operation_id")
                if isinstance(operation_id, str) and 0 < len(operation_id) <= 256:
                    payload["operation_id"] = operation_id
                if "operation" in msg:
                    payload["operation"] = msg["operation"]
                ev = Event(
                    session_id=msg.get("session_id", f"{agent}-session"),
                    agent=_to_agent(agent),
                    type=EventType.TOOL_PRE_EXECUTE,
                    timestamp=time.time(),
                    payload=payload,
                    client_os=client_os,
                    workspace_root=workspace_root,
                )
                ev._permit_request = True
                ev._principal = principal if connection_path is not None else self.conn_principal.get(agent)
                self._note_session(agent, ws, ev.session_id)
                file_call = tool.lower() not in COMMAND_TOOLS and (
                    bool(payload['path']) or payload.get('operation') in ('read', 'write') or tool.lower() in {
                        'read', 'read_file', 'readfile', 'write', 'write_file', 'edit', 'edit_file',
                        'delete', 'delete_file', 'move', 'move_file', 'rename', 'rename_file'})
                # The application always has an audit store. Transport-only callbacks may omit it.
                enforce = file_call and (self.instruction_store is not None or bool(client_os))
                targets = []
                path_ctx = resolve_path_context(payload, None, None)
                if enforce:
                    if isinstance(path_ctx, PathError):
                        raise LeasePathError(path_ctx.error_code)
                    if ev._principal and 'admin' not in ev._principal.roles and self.instruction_store:
                        binding = await self.instruction_store.get_binding(ev.session_id)
                        if not binding or binding.get('principal') != ev._principal.subject:
                            raise LeasePathError('E_SESSION_SCOPE')
                    targets = msg.get('file_targets') or [dict(path=payload['path'], mode=payload.get('operation'),
                                                              lease_id=msg.get('lease_id'))]
                    if (not isinstance(targets, list) or not 1 <= len(targets) <= 16
                            or any(not isinstance(item, dict) for item in targets)
                            or targets[0].get('path') != payload['path']
                            or any(item.get('mode') != payload.get('operation') for item in targets)
                            or payload.get('operation') not in ('read', 'write')
                            or ('move' in tool.lower() or 'rename' in tool.lower()) and len(targets) < 2):
                        raise LeasePathError('E_FILE_TARGETS_REQUIRED')
                    for target in targets:
                        await self.check_file_lease(ws, target.get('path'), target.get('mode'), ev.session_id,
                            lease_id=target.get('lease_id'), operation_id=payload.get('operation_id') or payload.get('call_id') or '',
                            context=path_ctx)

                def target_event(index):
                    if index == 0:
                        return ev
                    extra = dict(payload, path=targets[index]['path'], parent_operation_id=payload.get('operation_id'))
                    for key in ('operation_id', 'call_id'):
                        if key in extra:
                            extra[key] += f':target:{index}'
                    child = Event(session_id=ev.session_id, agent=ev.agent, type=ev.type,
                                  timestamp=ev.timestamp, payload=extra, client_os=client_os, workspace_root=workspace_root)
                    child._permit_request, child._principal = True, ev._principal
                    return child

                pending = None
                if len(targets) > 1:
                    # Discover missing approvals without consuming earlier once-only grants.
                    for index, target in enumerate(targets):
                        preview = await PermissionService(self.instruction_store).check(
                            target['mode'], target['path'], ev.session_id, request_ctx=payload,
                            strict=True, legacy_fallback=False, unbound_policy='deny', permit_request=True)
                        if preview.decision != 'allow':
                            pending = index
                            break
                if pending is not None:
                    result = await self.event_handler(target_event(pending))
                    result['approval_path'] = targets[pending]['path']
                else:
                    result = await self.event_handler(ev)
                    if result.get('verdict') == 'ok':
                        for index in range(1, len(targets)):
                            result = await self.event_handler(target_event(index))
                            if result.get('verdict') != 'ok':
                                result['approval_path'] = targets[index]['path']
                                break
                if enforce and result.get('verdict') == 'ok':
                    for target in targets:
                        await self.check_file_lease(ws, target['path'], target['mode'], ev.session_id,
                            lease_id=target['lease_id'], operation_id=payload.get('operation_id') or payload.get('call_id') or '',
                            context=path_ctx)
                verdict = result.get("verdict", "ok")
                decision = {"block": "deny", "suspicious": "ask"}.get(verdict, "allow")
                reason = result.get("reason", "")
                metadata = {key: result[key] for key in ("approval_id", "approval_path", "expires_at", "error_code", "hint", "default_hit")
                            if key in result}
            except LeasePathError as exc:
                decision, reason = 'deny', '文件租约或资源身份核验失败'
                metadata = {'error_code': exc.code}
                if self.instruction_store is not None:
                    await self.instruction_store.insert_admin_audit(
                        principal.subject if principal else None, 'file_lease_check', str(msg.get('path', '')),
                        result='denied', error_code=exc.code)
            except Exception as e:  # noqa: BLE001
                decision, reason = "deny", f"hub error（fail-closed）: {e}"
            print(f"[AgentGuard] permit from {agent}: decision={decision} reason={reason}")
            await ws.send_json({
                "type": "permit_response",
                "request_id": msg.get("request_id"),
                "decision": decision,
                "reason": reason,
                **metadata,
            })

        elif t in ("lease_request", "lease_validate"):
            connection_id = self.connection_ids.get(ws)
            per_call = msg.get("per_call") is True
            owner = uuid.uuid4().hex if per_call else msg.get("session_id", agent)
            base = connection_path if connection_path is not None else self.conn_ctx.get(agent, {})
            request_ctx = {
                "client_os": msg.get("client_os") or base.get("client_os"),
                "host": base.get("host"),
                "workspace_root": msg.get("workspace_root")
                or base.get("workspace_root"),
            }
            path = msg.get("path", "")
            mode = msg.get("mode", "write")
            request_id = msg.get("request_id")
            ctx = resolve_path_context(request_ctx, None, None)
            if isinstance(ctx, PathError):
                granted, expires_at, lease_id = False, 0.0, ""
                error_code = ctx.error_code
                resource_identity = ""
            else:
                try:
                    target = canonicalize(path, ctx)
                    if target.error_code or target.unresolved:
                        raise LeasePathError(target.error_code or "E_PATH_UNRESOLVED")
                    resource_identity = canonical_lease_key(path, ctx)
                    if self.resource_resolver is not None:
                        resource_identity = await self.resource_resolver(msg.get("resource"), path, ctx, msg)
                    if t == "lease_validate":
                        lease_id = str(msg.get("lease_id") or "")
                        proof = self.file_grants.get(lease_id)
                        if proof:
                            await self.check_file_lease(ws, path, mode, msg.get('session_id') or proof['session_id'],
                                                       lease_id=lease_id, context=ctx)
                        granted = self.lease.owns(lease_id, resource_identity, connection_id, mode)
                        expires_at = 0.0
                    else:
                        granted, expires_at, lease_id = self.lease._acquire_key(
                            resource_identity, owner, mode, 0 if per_call else int(msg.get("ttl_ms", 0)),
                            connection_id=connection_id)
                        if granted:
                            proof = dict(key=resource_identity, local_identity=target.identity, context=ctx,
                                connection_id=connection_id, session_id=msg.get('session_id', ''),
                                per_call=per_call, operation_id=None, resource=msg.get('resource'))
                            self.file_grants[lease_id] = proof
                            history_key = (connection_id, proof['session_id'], target.identity)
                            self.file_resources.pop(history_key, None)
                            self.file_resources[history_key] = proof.copy()
                            while len(self.file_resources) > 4096:
                                self.file_resources.popitem(last=False)
                    error_code = None if granted else "E_LEASE_CONFLICT"
                except LeasePathError as exc:
                    granted, expires_at, lease_id = False, 0.0, ""
                    error_code = exc.code
                    resource_identity = ""
            await ws.send_json({
                "type": "lease_validation" if t == "lease_validate" else "lease_result",
                "request_id": request_id,
                "per_call": per_call,
                "resource_identity": resource_identity,
                "granted": granted,
                "mode": mode,
                "expires_at": expires_at,
                "lease_id": lease_id,
                "error_code": error_code,
            })
            if self.instruction_store is not None:
                await self.instruction_store.insert_admin_audit(
                    principal.subject if principal else None, "lease_grant", resource_identity or path,
                    result="ok" if granted else "denied",
                    error_code=error_code)

        elif t == "lease_release":
            lease_id = str(msg.get("lease_id") or "")
            if lease_id:
                released = self.lease.release_by_id(lease_id, self.connection_ids.get(ws))
                if released:
                    self.file_grants.pop(lease_id, None)
                target = lease_id
            else:
                released = self.lease.release(
                    msg.get("path", ""), msg.get("session_id", agent), self.connection_ids.get(ws))
                target = msg.get("path", "")
            await ws.send_json({
                "type": "lease_release_ack",
                "request_id": msg.get("request_id"),
                "lease_id": lease_id,
                "released": released,
            })
            if self.instruction_store is not None:
                await self.instruction_store.insert_admin_audit(
                    None, "lease_release", target,
                    result="ok" if released else "not_found")

        elif t == "heartbeat":
            connection_id = self.connection_ids.get(ws)
            ids = msg.get("lease_ids")
            if isinstance(ids, list) and connection_id:
                self.lease.renew_ids(connection_id, {i for i in ids if isinstance(i, str)})
            else:
                self.lease.renew_owner(msg.get("session_id", agent), int(msg.get("ttl_ms", 0)), connection_id)

        elif t == "instruction_ack":
            instruction_id = str(msg.get("instruction_id") or "")
            waiter = self.rollback_waiters.get(instruction_id)
            if waiter is not None:
                expected_socket, future = waiter
                if expected_socket is ws and not future.done():
                    future.set_result(msg)
                return
            # F-011：回执必须更新状态；未知 id 只记 orphan 审计，不关闭连接。
            if self.instruction_store is None:
                return
            state = "executed" if bool(msg.get("ok")) else "failed"
            outcome = await self.instruction_store.finalize_instruction(
                instruction_id, state,
                reason=msg.get("reason"),
                error_code=msg.get("error_code"))
            if outcome == "orphan":
                await self.instruction_store.insert_admin_audit(
                    None, "orphan_ack", instruction_id, result="orphan")

    async def _send_instruction(self, ws: WebSocket, action: str,
                                scope: str, args: dict,
                                instruction_id: str | None = None) -> bool:
        await ws.send_json({
            "type": "instruction",
            "instruction_id": instruction_id or str(uuid.uuid4()),
            "action": action, "scope": scope, "args": args,
        })
        return True

    async def restore_snapshot(self, agent, connection_id, args):
        ws = self.conns.get(agent)
        if (ws is None or self.connection_ids.get(ws) != connection_id
                or self.capabilities(agent).get("rollback") is not True):
            return {"result": "failed", "reason": "原宿主连接不可用，或宿主未声明安全写回能力。"}
        ctx = resolve_path_context(self.conn_ctx.get(agent, {}), None, None)
        if isinstance(ctx, PathError):
            return dict(result='failed', reason='缺少原宿主路径上下文', error_code=ctx.error_code)
        target = canonicalize(args['path'], ctx)
        if target.error_code or target.unresolved or not target.is_absolute:
            return dict(result='failed', reason='回滚目标路径无效', error_code='E_RESOURCE_PATH')
        previous = self.file_resources.get((connection_id, args['session_id'], target.identity))
        try:
            if self.resource_resolver is not None:
                if not previous:
                    raise LeasePathError('E_FILE_LEASE_REQUIRED')
                key = await self.resource_resolver(previous['resource'], args['path'], previous['context'], {
                    'type': 'lease_validate', 'session_id': args['session_id'], 'mode': 'write'})
                if key != previous['key']:
                    raise LeasePathError('E_RESOURCE_PATH_CHANGED')
            else:
                key = canonical_lease_key(args['path'], ctx)
            granted, _, lease_id = self.lease._acquire_key(key, uuid.uuid4().hex, 'write', 30000,
                                                        connection_id=connection_id)
            if not granted:
                raise LeasePathError('E_LEASE_CONFLICT')
        except LeasePathError as exc:
            return dict(result='conflict', reason='回滚资源或写租约核验失败', error_code=exc.code)
        self.file_grants[lease_id] = dict(key=key, local_identity=target.identity, context=ctx,
            connection_id=connection_id, session_id=args['session_id'], per_call=True,
            operation_id=None, resource=previous['resource'] if previous else None)
        outcome = None
        try:
            outcome = await self._restore_with_lease(ws, connection_id, dict(args, lease_id=lease_id))
            return outcome
        finally:
            if outcome is not None and outcome.get('result') != 'unconfirmed':
                self.lease.release_by_id(lease_id, connection_id)
                self.file_grants.pop(lease_id, None)

    async def query_file_evidence(self, agent, session_id, path, include_text=False):
        """Read-only, bounded host query under the same resource coordination as tool calls."""
        if include_text and not allow_message_body.get():
            return dict(ok=False, error_code='E_SPACE_BODY_DISABLED')
        ws = self.conns.get(agent)
        if ws is None:
            return dict(ok=False, error_code='E_EVIDENCE_HOST_OFFLINE')
        if self.capabilities(agent).get('evidence_read') is not True:
            return dict(ok=False, error_code='E_EVIDENCE_HOST_UPGRADE')
        connection_id = self.connection_ids.get(ws)
        ctx = resolve_path_context(self.conn_ctx.get(agent, {}), None, None)
        if isinstance(ctx, PathError):
            return dict(ok=False, error_code=ctx.error_code)
        target = canonicalize(path, ctx)
        if target.error_code or target.unresolved or not target.is_absolute:
            return dict(ok=False, error_code='E_RESOURCE_PATH')
        previous = self.file_resources.get((connection_id, session_id, target.identity))
        lease_id, confirmed = None, False
        try:
            if self.resource_resolver:
                if not previous:
                    raise LeasePathError('E_FILE_LEASE_REQUIRED')
                key = await self.resource_resolver(previous['resource'], path, previous['context'], {
                    'type': 'lease_validate', 'session_id': session_id, 'mode': 'read'})
                if key != previous['key']:
                    raise LeasePathError('E_RESOURCE_PATH_CHANGED')
            else:
                key = canonical_lease_key(path, ctx)
            granted, _, lease_id = self.lease._acquire_key(key, uuid.uuid4().hex, 'read', 30000,
                                                        connection_id=connection_id)
            if not granted:
                raise LeasePathError('E_LEASE_CONFLICT')
            self.file_grants[lease_id] = dict(key=key, local_identity=target.identity, context=ctx,
                connection_id=connection_id, session_id=session_id, per_call=True,
                operation_id=None, resource=previous['resource'] if previous else None)
            instruction_id = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            self.rollback_waiters[instruction_id] = (ws, future)
            try:
                await self._send_instruction(ws, 'verify_file', 'evidence', dict(path=target.path,
                    session_id=session_id, lease_id=lease_id, include_text=bool(include_text)), instruction_id)
                reply = await asyncio.wait_for(future, timeout=8)
                confirmed = True
                if not reply.get('ok') or not isinstance(reply.get('evidence'), dict):
                    return dict(ok=False, error_code=reply.get('error_code', 'E_EVIDENCE_UNAVAILABLE'))
                value = reply['evidence']
                if (type(value.get('exists')) is not bool or type(value.get('bytes')) is not int
                        or not 0 <= value['bytes'] <= 1024 * 1024
                        or (value['exists'] and (not isinstance(value.get('sha256'), str)
                            or not re.fullmatch('[0-9a-f]{64}', value['sha256'])))
                        or (not value['exists'] and (value.get('sha256') is not None or value['bytes'] != 0 or 'text' in value))
                        or set(value) - {'exists', 'sha256', 'bytes', 'text', 'text_unavailable'}
                        or len(json.dumps(value)) > 20000 or value.get('text') is not None
                        and (not include_text or not isinstance(value['text'], str) or len(value['text']) > 8192)):
                    raise LeasePathError('E_EVIDENCE_INVALID')
                await self.check_file_lease(ws, path, 'read', session_id, lease_id=lease_id)
                return dict(ok=True, evidence={**value, 'agent': agent, 'connection_id': connection_id,
                                               'resource_identity': key})
            finally:
                self.rollback_waiters.pop(instruction_id, None)
        except LeasePathError as exc:
            return dict(ok=False, error_code=exc.code)
        except (asyncio.TimeoutError, OSError, RuntimeError, WebSocketDisconnect):
            return dict(ok=False, error_code='E_EVIDENCE_UNCONFIRMED')
        finally:
            if lease_id and confirmed:
                self.lease.release_by_id(lease_id, connection_id)
                self.file_grants.pop(lease_id, None)

    async def _restore_with_lease(self, ws, connection_id, args):
        instruction_id = uuid.uuid4().hex
        self.rollback_reports[instruction_id] = (
            connection_id, args["session_id"], args["operation_id"], args["path"],
        )
        if len(self.rollback_reports) > 256:
            self.rollback_reports.popitem(last=False)
        future = asyncio.get_running_loop().create_future()
        self.rollback_waiters[instruction_id] = (ws, future)
        try:
            async def exchange():
                await self._send_instruction(ws, "rollback_restore", "operation", args, instruction_id)
                return await future

            reply = await asyncio.wait_for(exchange(), timeout=10)
        except (TimeoutError, asyncio.TimeoutError, RuntimeError, OSError, WebSocketDisconnect):
            return {"result": "unconfirmed", "reason": "未收到已验证的宿主回执，请核对文件实际状态。"}
        finally:
            self.rollback_waiters.pop(instruction_id, None)
        if reply.get("operation_id") != args["operation_id"]:
            return {"result": "unconfirmed", "reason": "宿主回执的操作标识不匹配。"}
        if reply.get("result") == "conflict":
            return {"result": "conflict", "reason": "宿主当前文件与预期摘要不一致。",
                    "error_code": "E_ROLLBACK_CONFLICT"}
        if reply.get("ok") is True:
            if args.get('remove') is True:
                if (reply.get('result') == 'success' and reply.get('removed') is True
                        and reply.get('content_digest') is None):
                    return {'result': 'success', 'removed': True, 'noop': reply.get('noop') is True}
                return {'result': 'unconfirmed', 'reason': '未收到宿主已恢复为不存在的明确回执。'}
            if reply.get("result") == "success" and reply.get("content_digest") == args["content_digest"]:
                return {"result": "success", "noop": reply.get("noop") is True}
            return {"result": "unconfirmed", "reason": "宿主回报的写回摘要与快照不一致。"}
        return {"result": "failed", "reason": "宿主报告写回失败。"}

    def capabilities(self, agent: str) -> dict:
        """返回 hello 声明的能力；没有声明返回空字典（按不支持处理）。"""
        return dict(self.conn_caps.get(agent) or {})

    def is_connected(self, agent: str) -> bool:
        """agent 是否有活跃连接。"""
        return self.conns.get(agent) is not None

    async def send_instruction(self, agent: str, action: str,
                               scope: str = "turn", args: dict | None = None,
                               instruction_id: str | None = None) -> bool:
        """供 control.py 调用：向指定 agent 下发指令。agent 未连接返回 False。"""
        ws = self.conns.get(agent)
        if ws is None:
            return False
        return await self._send_instruction(
            ws, action, scope, args or {}, instruction_id)
