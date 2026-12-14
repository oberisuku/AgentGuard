"""Read-only command reminders from the authoritative permit audit, without command arguments."""
import json

from .command_decision import COMMAND_TOOLS, soft_risk_features
from .permission_reviews import page_predicates, scoped_read, transaction


async def list_commands(store, principal, session_id, limit, cursor, after_id, policy):
    async with transaction(store) as db:
        if session_id:
            await scoped_read(db, principal, session_id)
        clauses, args = page_predicates(principal, session_id, None, cursor, 'a')
        if after_id is not None:
            clauses += ' AND a.id>?'
            args.append(after_id)
        order = 'ASC' if after_id is not None else 'DESC'
        # Successful permits become reminders only after a matching result. Use the result's
        # monotonically increasing audit ID so a late result cannot fall behind a poll cursor.
        async with db.execute(
            """WITH notices AS (
                SELECT a.id AS permit_audit_id,a.session_id,a.task_id,a.agent,a.timestamp,a.verdict,a.payload,
                    CASE WHEN a.verdict='ok' THEN (
                        SELECT min(r.id) FROM audit_log r
                        WHERE r.type='tool_result' AND r.id>a.id AND r.session_id=a.session_id
                        AND (r.task_id IS NULL OR r.task_id=a.task_id) AND r.agent=a.agent AND json_valid(r.payload)
                        AND (json_extract(r.payload,'$.task_id') IS NULL OR json_extract(r.payload,'$.task_id')=a.task_id)
                        AND coalesce(json_extract(r.payload,'$.operation_id'),json_extract(r.payload,'$.call_id'))
                            =coalesce(json_extract(a.payload,'$.operation_id'),json_extract(a.payload,'$.call_id'))
                    ) ELSE a.id END AS id
                FROM audit_log a WHERE a.type='tool_pre_execute' AND json_valid(a.payload)
                AND json_extract(a.payload,'$.strict_context')=1
                AND json_type(a.payload,'$.command_decision')='object'
            ) SELECT a.*,(SELECT timestamp FROM audit_log r WHERE r.id=a.id) AS notification_at
                FROM notices a WHERE a.id IS NOT NULL""" + clauses
            + f' ORDER BY a.id {order} LIMIT ?', (*args, limit + 1),
        ) as rows:
            entries = [dict(row) for row in await rows.fetchall()]
    items = []
    for row in entries[:limit]:
        payload = json.loads(row['payload'])
        command = payload['command_decision']
        # Only normalized tool identifiers and recognized risk features may leave the audit store.
        tool = command.get('tool', '')
        tool = tool if isinstance(tool, str) and tool in (COMMAND_TOOLS | set(policy.commandGuardList)) else '其他命令工具'
        items.append(dict(notification_id=row['id'], session_id=row['session_id'], task_id=row['task_id'],
            agent=row['agent'], occurred_at=row['notification_at'], tool=tool,
            operation_id=payload.get('operation_id') or payload.get('call_id'),
            decision={'ok': 'allow', 'suspicious': 'ask', 'block': 'deny'}[row['verdict']],
            command_guard=command.get('command_guard', 'on'), in_guard_list=command.get('in_guard_list') is True,
            destructive=command.get('destructive') is True,
            risk_tokens=soft_risk_features(command.get('risk_tokens'), policy),
            policy_version=command.get('policy_version'),
            status='result_recorded' if row['verdict'] == 'ok' else 'decision_recorded'))
    return dict(items=items,
        next_cursor=items[-1]['notification_id'] if after_id is None and len(entries) > limit else None,
        next_after=items[-1]['notification_id'] if after_id is not None and len(entries) > limit else None)
