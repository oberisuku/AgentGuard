"""Host-bound handoff. CodeArts writes through its normal tools, the Hub only reads."""
from __future__ import annotations

import json

from fastapi import HTTPException
from pydantic import Field

from . import dependencies as dag, live_recheck as live, verification_api as verification
from .cascade import encode
from .permission import PermissionService
from .permission_reviews import one
from .planning import Model, Run, pointer
from .repair import patch_json


class Submission(Model):
    candidate_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    session_id: str = Field(min_length=1, max_length=200)
    parent_run_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')


def require(ok, code='E_DELIVERY_CHANGED'):
    if not ok:
        raise HTTPException(409, code)


async def check_binding(db, task, candidate_id, plan, contract, session_id, actor):
    host = contract.delivery
    require(host and host.session_id == session_id, 'E_VERIFY_SESSION')
    binding = await one(db, '''SELECT principal,runtime_active FROM session_bindings
        WHERE session_id=? AND task_id=?''', (session_id, task))
    if not binding or binding['principal'] != actor or binding['runtime_active'] == 0:
        raise HTTPException(403, 'E_SESSION_SCOPE')
    current = await one(db, """SELECT id FROM planning_records WHERE task_id=? AND kind='contract'
        ORDER BY rowid DESC LIMIT 1""", (task,))
    require(current and current['id'] == plan.contract_id, 'E_DELIVERY_CONTRACT')
    review = await one(db, """SELECT document FROM planning_records WHERE task_id=? AND kind='review'
        AND json_extract(document,'$.candidate_id')=? ORDER BY rowid DESC LIMIT 1""", (task, candidate_id))
    require(review and json.loads(review['document'])['feasible'], 'E_PLAN_REVIEW_REQUIRED')


async def latest(db, task, candidate_id):
    row = await one(db, """SELECT id,document FROM planning_records WHERE task_id=? AND kind='run'
        AND json_extract(document,'$.candidate_id')=? ORDER BY rowid DESC LIMIT 1""", (task, candidate_id))
    if row:
        row['document'] = json.loads(row['document'])
    return row


async def receipt(db, task, contract, row):
    if not row:
        return dict(stage='write_draft')
    doc = row['document']
    review = await one(db, """SELECT document FROM planning_records WHERE task_id=? AND kind='run_review'
        AND json_extract(document,'$.run_id')=?""", (task, row['id']))
    case = await verification.load_case(db, task, doc['verification_id'])
    view = await verification.view(db, case)
    state = view['trusted_state']
    advice = state['feedback']
    out = dict(run_id=row['id'], case_id=case['id'], stage='human_review',
               parent_run_id=doc['delivery']['parent_run_id'], checked=advice.get('checked', 0),
               sha256=doc['verification']['artifacts'][contract.artifacts[0].id]['sha256'])
    if review:
        out['stage'] = json.loads(review['document'])['status']
    elif state['gaps']:
        out['stage'] = ('source_changed' if any(g['reason'] == 'changed' for g in state['gaps'])
                        else 'wait_for_evidence')
    elif advice['advice'] == 'revise_artifact' and not out['parent_run_id'] and not advice['hub_nodes']:
        out['stage'] = 'revise_fields'
        out['fields'] = [t.model_dump() for t in contract.verification.recheck.targets
                         if t.node_id in advice['artifact_nodes']]
    elif advice['advice'] == 'checked_match' and state['action'] == 'ready':
        out['stage'] = 'await_acceptance'
    return out


async def read_file(store, hub, task, session, actor, path):
    binding = await store.get_binding(session)
    if (not binding or binding['task_id'] != task or binding.get('runtime_active') == 0
            or binding.get('principal') != actor):
        raise HTTPException(403, 'E_SESSION_SCOPE')
    permission = await PermissionService(store).check('read', path, session, strict=True,
        legacy_fallback=False, unbound_policy='deny', permit_request=False)
    if permission.decision != 'allow':
        raise HTTPException(403, 'E_DELIVERY_READ')
    response = await hub.query_file_evidence('codearts', session, path, True)
    value = response.get('evidence', {})
    require(response.get('ok') and value.get('exists') and isinstance(value.get('text'), str),
            'E_DELIVERY_EVIDENCE')
    raw = value['text'].encode('utf-8')
    require(0 < len(raw) <= 8192 and len(raw) == value.get('bytes')
            and dag.digest(raw) == value.get('sha256'), 'E_DELIVERY_EVIDENCE')
    return raw, value.get('resource_identity') or path


def check_patch(original, revised, fields):
    """Allow whitespace changes, but only marked numeric values may differ."""
    try:
        new = dag.parse('json', revised)
        edits = {item['pointer']: str(pointer(new, item['pointer'])) for item in fields}
        for value in edits.values():
            live._number(value)
        expected = dag.parse('json', patch_json(original, edits))
        require(dag.typed(expected) == dag.typed(new), 'E_DELIVERY_FIELDS')
    except (TypeError, ValueError, KeyError, IndexError, RecursionError, ArithmeticError):
        raise HTTPException(409, 'E_DELIVERY_FIELDS') from None


async def capture(store, hub, task, contract, actor, body, parent, feedback):
    host = contract.delivery
    inputs, identities = {}, set()

    async def read(path):
        raw, identity = await read_file(store, hub, task, host.session_id, actor, path)
        require(identity not in identities, 'E_DELIVERY_PATH')
        identities.add(identity)
        return raw

    require(dag.digest(await read(host.initial_path)) == contract.initial_state_sha256, 'E_DELIVERY_INITIAL')
    for item in contract.inputs:
        spec = next(r for r in contract.verification.requirements if r.source == 'file' and r.input_id == item.id)
        raw = await read(spec.path)
        require(dag.digest(raw) == item.sha256, 'E_DELIVERY_SOURCE')
        inputs[item.id] = raw
    key = contract.artifacts[0].id
    raw = await read(host.draft_path)
    if parent:
        require(dag.digest(raw) == feedback['sha256'], 'E_DELIVERY_ORIGINAL')
        revised = await read(host.revision_path)
        check_patch(raw, revised, feedback['fields'])
        # A faulty revision must not consume the only child slot.
        try:
            config = contract.verification.recheck
            graph = contract.verification.dependency_graph
            files = {r.id: inputs[r.input_id] for r in contract.verification.requirements if r.source == 'file'}
            _, sources, _ = live.prepare(graph, config)
            claims = live.claims(config, {key: revised})
            for node in graph:
                if node.id in claims:
                    number = live.replay(sources[node.id], node.kind, files)
                    require(claims[node.id] == dag.fingerprint(str(number)), 'E_DELIVERY_FIELDS')
        except live.INVALID_EVIDENCE:
            raise HTTPException(409, 'E_DELIVERY_FIELDS') from None
        raw = revised
    return Run(candidate_id=body.candidate_id, verification_session_id=host.session_id,
               initial_state_sha256=contract.initial_state_sha256,
               inputs=[encode(k, v) for k, v in inputs.items()], artifacts=[encode(key, raw)])


async def check_final_files(store, hub, task, contract, actor, doc):
    host = contract.delivery
    path = host.revision_path if doc['delivery']['parent_run_id'] else host.draft_path
    for filename, digest in ((host.initial_path, contract.initial_state_sha256),
                             (path, doc['verification']['artifacts'][contract.artifacts[0].id]['sha256'])):
        raw, _ = await read_file(store, hub, task, host.session_id, actor, filename)
        require(dag.digest(raw) == digest, 'E_DELIVERY_CHANGED')
