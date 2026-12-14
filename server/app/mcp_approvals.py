"""Opt-in operator MCP bridge. Uses the Hub state machine; holds no private approvals."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

import httpx


class ApprovalBridgeError(ValueError):
    pass


@dataclass(frozen=True)
class ApprovalBridge:
    base_url: str
    read_token: str = field(default='', repr=False)
    admin_token: str = field(default='', repr=False)
    allow_writes: bool = False
    member_id: str = ''
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)

    def __post_init__(self):
        url = urlsplit(self.base_url)
        if (url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password
                or url.path not in ('', '/') or url.query or url.fragment
                or (url.scheme == 'http' and url.hostname not in ('127.0.0.1', 'localhost', '::1'))):
            raise ApprovalBridgeError('E_MCP_HUB_ORIGIN')

    async def request(self, method, path, *, write=False, params=None, body=None):
        if write and (not self.allow_writes or not self.admin_token):
            raise ApprovalBridgeError('E_MCP_READ_ONLY')
        token = self.admin_token if write else self.read_token
        if not token:
            raise ApprovalBridgeError('E_MCP_CREDENTIAL_REQUIRED')
        headers = {'X-AgentGuard-Token': token}
        if self.member_id:
            headers['X-AgentGuard-Member'] = self.member_id
        try:
            async with httpx.AsyncClient(base_url=self.base_url.rstrip('/'), headers=headers,
                                         timeout=10, follow_redirects=False, transport=self.transport) as client:
                if write:
                    identity = await client.get('/ui/auth', params={'include_subject': 'true'})
                    if identity.status_code != 200 or 'admin' not in identity.json().get('roles', []):
                        raise ApprovalBridgeError('E_MCP_ADMIN_REQUIRED')
                delivery = path.endswith('/planning/delivery')
                response = await client.request(method, path, params=params, json=body, timeout=120 if delivery else 10)
                if response.status_code not in (200, 201):
                    if delivery and response.status_code in (403, 409):
                        detail = response.json().get('detail')
                        if detail in ('E_VERIFY_SESSION', 'E_SESSION_SCOPE', 'E_PLAN_REVIEW_REQUIRED',
                                      'E_DELIVERY_READ', 'E_DELIVERY_EVIDENCE', 'E_DELIVERY_INITIAL',
                                      'E_DELIVERY_SOURCE', 'E_DELIVERY_ORIGINAL', 'E_DELIVERY_FIELDS',
                                      'E_DELIVERY_EXEC_REQUIRED', 'E_DELIVERY_PATH', 'E_DELIVERY_CONTRACT',
                                      'E_DELIVERY_CHANGED'):
                            raise ApprovalBridgeError(detail)
                    # Never relay arbitrary upstream text, URLs or credentials to an agent.
                    codes = {401: 'E_MCP_CREDENTIAL', 403: 'E_MCP_FORBIDDEN', 404: 'E_MCP_NOT_FOUND',
                             409: 'E_ALREADY_RESOLVED', 410: 'E_APPROVAL_EXPIRED', 422: 'E_MCP_INVALID'}
                    raise ApprovalBridgeError(codes.get(response.status_code, 'E_MCP_UPSTREAM'))
                return response.json()
        except (httpx.HTTPError, TypeError, KeyError, ValueError) as exc:
            if isinstance(exc, ApprovalBridgeError):
                raise
            raise ApprovalBridgeError('E_MCP_UPSTREAM') from None

    async def pending(self, session_id=None, task_id=None, limit=50, cursor=None):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ApprovalBridgeError('E_MCP_INVALID')
        if cursor is not None and (isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 1):
            raise ApprovalBridgeError('E_MCP_INVALID')
        params = {'limit': limit, **{key: value for key, value in dict(
            session_id=session_id, task_id=task_id, cursor=cursor).items() if value is not None}}
        return await self.request('GET', '/approvals/pending', params=params)

    async def decide(self, approval_id: int | str, action: Literal['approve', 'reject'], *, scope='once', reason=''):
        key = str(approval_id)
        if (isinstance(approval_id, bool) or not isinstance(approval_id, (int, str))
                or not key.isascii() or not key.isdecimal() or len(key) > 20 or int(key) < 1
                or action not in ('approve', 'reject') or scope not in ('once', 'session', 'task', 'long')
                or not isinstance(reason, str) or len(reason) > 1000):
            raise ApprovalBridgeError('E_MCP_INVALID')
        return await self.request('POST', f'/approvals/{key}/decide', write=True,
                                  body={'action': action, 'scope': scope, 'reason': reason})
