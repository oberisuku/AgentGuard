"""Server command decisions from versioned policy and reported tool features."""
from __future__ import annotations

from dataclasses import dataclass

from .models import Verdict
from .policy import Action, CommandPolicy

COMMAND_TOOLS = frozenset({
    'bash', 'pwsh', 'powershell', 'shell', 'sh', 'zsh', 'command', 'terminal', 'exec', 'run', 'execute',
})
READ_TOOLS = frozenset({
    'read', 'readfile', 'read_file', 'get_file', 'getfile', 'open', 'cat', 'view', 'preview',
})
FILE_TOOLS = frozenset({
    'read', 'readfile', 'read_file', 'get_file', 'getfile', 'open', 'cat', 'view', 'preview',
    'write', 'edit', 'editfile', 'writefile', 'createfile', 'patch', 'applypatch',
    'edit_file', 'write_file', 'create_file', 'apply_patch', 'multiedit', 'notebookedit',
    'deletefile', 'delete', 'delete_file', 'removefile', 'remove_file',
})
VERDICTS = {'allow': Verdict.OK, 'ask': Verdict.SUSPICIOUS, 'deny': Verdict.BLOCK}


@dataclass
class CommandDecision:
    policy: CommandPolicy
    tool: str
    action: Action
    basis: str
    in_guard_list: bool
    destructive: bool
    risk_tokens: tuple[str, ...]
    reported_risk_version: str | None
    parsed: bool | None
    known_read_only: bool = False
    readonly_task: bool | None = None

    def audit(self):
        return {
            'tool': self.tool, 'command_guard': 'on' if self.policy.guardCommands else 'off',
            'in_guard_list': self.in_guard_list, 'destructive': self.destructive,
            'risk_tokens': list(self.risk_tokens), 'risk_tokens_version': self.policy.risk_tokens_version,
            'reported_risk_tokens_version': self.reported_risk_version,
            'policy_version': self.policy.policy_version, 'parsed': self.parsed,
            'decision': self.action, 'basis': self.basis, 'readonly_task': self.readonly_task,
            'offline_fallback': False,
        }


def is_command(tool, payload, policy):
    if tool in COMMAND_TOOLS:
        return True
    if tool in FILE_TOOLS or payload.get('operation') is not None or payload.get('path'):
        return False
    return bool(tool) and (tool in policy.commandGuardList or payload.get('command_guard') in ('on', 'off'))


def soft_risk_features(values, policy):
    """Keep recognized feature words only, never arbitrary argument text."""
    if not isinstance(values, list):
        return []
    vocabulary = set(policy.deny_tokens) | set(policy.ask_tokens) | set(policy.allow_tokens)
    reported = {value.strip().lower() for value in values[:64]
                if isinstance(value, str) and len(value) <= 128}
    return sorted(reported & vocabulary)


def classify_command(tool, payload, policy):
    raw_tokens = payload.get('risk_tokens')
    vocabulary = set(policy.deny_tokens) | set(policy.ask_tokens) | set(policy.allow_tokens)
    tokens = set()
    if isinstance(raw_tokens, list):
        tokens.update(value.strip().lower() for value in raw_tokens if isinstance(value, str))
    listed = tool in policy.commandGuardList
    destructive = payload.get('destructive') is True
    parsed = payload.get('parsed')
    parsed = parsed if isinstance(parsed, bool) else None
    version = payload.get('risk_tokens_version')
    version = version if isinstance(version, str) else None
    deny = tokens.intersection(policy.deny_tokens)
    ask = tokens.intersection(policy.ask_tokens)
    allow = tokens.intersection(policy.allow_tokens)

    known_read_only = False
    if not policy.guardCommands:
        action, basis = 'allow', 'command_guard_off'
    elif destructive or deny:
        action, basis = 'deny', 'destructive=true' if destructive else 'deny_tokens: ' + ', '.join(sorted(deny))
    elif not listed:
        action, basis = policy.out_of_list_action, 'out_of_list_action'
    elif parsed is False:
        action, basis = policy.unparsable_action, 'unparsable_action'
    elif ask:
        action, basis = 'ask', 'ask_tokens: ' + ', '.join(sorted(ask))
    elif allow and parsed is True and version == policy.risk_tokens_version:
        action, basis, known_read_only = 'allow', 'allow_tokens: ' + ', '.join(sorted(allow)), True
    else:
        action, basis = policy.unknown_action, 'unknown_action'

    return CommandDecision(policy, tool, action, basis, listed, destructive,
                           tuple(sorted(tokens & vocabulary)), version, parsed, known_read_only)
