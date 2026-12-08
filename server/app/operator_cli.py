"""Local operator commands for task setup, approval and connection diagnostics."""
from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote


class HubResponseError(RuntimeError):
    def __init__(self, status: int, raw: bytes):
        message = raw.decode(errors="replace")
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        try:
            payload = json.loads(message)
        except ValueError:
            payload = None
        self.detail = payload.get("detail") if isinstance(payload, dict) else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("agents")
    for command in ("show", "approve-once", "reject"):
        sub = commands.add_parser(command)
        sub.add_argument("task")
        sub.add_argument("id", type=int)
    setup = commands.add_parser("create-workspace")
    setup.add_argument("task", help="New task identifier")
    setup.add_argument("root", help="Absolute workspace root")
    setup.add_argument("--os", required=True, choices=("windows", "posix"))
    setup.add_argument("--access", choices=("read", "write"), default="read")
    cleanup = commands.add_parser("cleanup-placeholder", help="Offline cleanup of the old sample binding")
    cleanup.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "cleanup-placeholder":
        try:
            database = args.db.resolve(strict=True)
            with sqlite3.connect(database.as_uri() + "?mode=rw", uri=True) as opened:
                row = opened.execute("SELECT task_id FROM session_bindings WHERE session_id=?",
                                     ("<session_id>",)).fetchone()
                if row is None:
                    print("没有历史占位绑定")
                    return 0
                print(f"数据库 {database}，占位绑定任务 {row[0]}")
                if input("请关闭 Hub，输入 cleanup 确认生成备份并清理: ").strip() != "cleanup":
                    return 1
                from tempfile import mkstemp

                fd, backup = mkstemp(prefix=database.name + ".", suffix=".bak", dir=database.parent)
                os.close(fd)
                with sqlite3.connect(backup) as copied:
                    opened.backup(copied)
                count = opened.execute(
                    "DELETE FROM session_bindings WHERE session_id=? AND task_id=?",
                    ("<session_id>", row[0])).rowcount
            print(f"已清理 {count} 行，备份 {backup}")
            return 0
        except (OSError, sqlite3.Error, EOFError) as error:
            print(str(error), file=sys.stderr)
            return 1
    credential = os.getenv("AGENTGUARD_ADMIN_TOKEN") or getpass.getpass("Hub admin token: ")
    if not credential:
        parser.error("需要管理凭证")

    def request(method: str, path: str, body: dict | None = None):
        client = http.client.HTTPConnection("127.0.0.1", args.port, timeout=8)
        try:
            client.request(method, path, json.dumps(body) if body is not None else None,
                           {"Content-Type": "application/json", "X-AgentGuard-Token": credential})
            response = client.getresponse()
            raw = response.read()
            if response.status >= 300:
                raise HubResponseError(response.status, raw)
            return json.loads(raw) if raw else None
        finally:
            client.close()

    def show(data):
        print(json.dumps(data, ensure_ascii=False, indent=2))

    try:
        if args.command == "agents":
            show(request("GET", "/agents"))
            return 0
        task_url = "/tasks/" + quote(args.task, safe="")
        if args.command == "create-workspace":
            from .pathutil import PathContext, canonicalize

            root = args.root
            resolved = canonicalize(root, PathContext(args.os, None))
            if resolved.error_code or resolved.unresolved:
                parser.error("root 必须是对应操作系统的绝对路径")
            show(request("POST", "/tasks", {
                "task_id": args.task, "goal": "Workspace access", "work_dir": root,
                "client_os": args.os, "workspace_root": root,
            }))
            show(request("POST", task_url + "/permissions", {
                "path": root.rstrip("/\\") + "/**", "level": args.access,
            }))
            return 0
        url = f"{task_url}/authorizations/{args.id}"
        item = request("GET", url)
        show({name: item.get(name) for name in (
            "id", "task_id", "session_id", "path", "operation", "confirmed", "consumed_at")})
        if args.command != "show":
            decision = "confirm" if args.command == "approve-once" else "reject"
            if input(f"输入 {decision} 确认操作: ").strip() != decision:
                print("已取消")
                return 1
            body = {"action": decision, "one_time": decision == "confirm"}
            confirm_url = url + "/confirm"
            try:
                result = request("POST", confirm_url, body)
            except HubResponseError as error:
                if (decision != "confirm" or error.status != 422
                        or error.detail != "confirmed_by is required"):
                    raise
                operator = input("操作者（兼容模式）: ").strip()
                if not operator:
                    print("已取消，申请仍待确认")
                    return 1
                result = request("POST", confirm_url, {**body, "confirmed_by": operator})
            show(result)
        return 0
    except (OSError, ValueError, RuntimeError, EOFError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
