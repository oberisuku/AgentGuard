"""D08-B: bounded, in-memory correction of contract-bound JSON numbers."""
from __future__ import annotations

import base64
from copy import deepcopy
import json
import re
import time

from fastapi import HTTPException

from . import dependencies as dag
from . import live_recheck as live
from . import verification_api as verification
from .permission_reviews import one, transaction
from .planning import decode, pointer, verify_run
from .verification import fact_condition, route_case


# Match complete string literals before numbers. Only the selected number tokens
# will be replaced, preserving whitespace, escape sequences and all other bytes.
_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?')


def patch_json(raw, changes):
    text = raw.decode('utf-8')
    slots = []

    def number(_):
        token = object()
        slots.append(token)
        return token

    parsed = json.loads(text.removeprefix('\ufeff'), parse_int=number, parse_float=number,
                        object_pairs_hook=dag.unique_object, parse_constant=dag.reject_constant)
    replacements = {pointer(parsed, path): value for path, value in changes.items()}
    if len(replacements) != len(changes) or not replacements.keys() <= set(slots):
        raise ValueError('ambiguous or non-numeric field')
    numbers = [m for m in _TOKENS.finditer(text) if not m[0].startswith('"')]
    if len(numbers) != len(slots):
        raise ValueError('ambiguous JSON tokens')
    chunks, offset = [], 0
    for slot, match in zip(slots, numbers):
        if slot in replacements:
            chunks.extend((text[offset:match.start()], replacements[slot]))
            offset = match.end()
    return (''.join(chunks) + text[offset:]).encode('utf-8')


def revise(contract, body, state, capture, changed):
    """Regenerate only divergent fields and verify their exact serialized values."""
    policy = contract.verification
    config = policy.recheck
    graph = policy.dependency_graph
    _, sources, _ = live.prepare(graph, config)
    targets = {t.node_id: t for t in config.targets}
    kinds = {n.id: n.kind for n in graph}
    artifacts = decode(body.artifacts)
    edits, expected = {}, {}
    for key in changed:
        target = targets[key]
        value = str(capture['baseline'][key]['value'])
        exact = live.replay(sources[key], kinds[key], capture['files'])
        if live._number(value) != exact:
            raise ValueError('Hub and independent computation disagree')
        expected[key] = dag.fingerprint(str(exact))
        edits.setdefault(target.artifact_id, {})[target.pointer] = value
    for key, mapping in edits.items():
        artifacts[key] = patch_json(artifacts[key], mapping)
    if live.claims(config, artifacts) != {**state['recheck_claims'], **expected}:
        raise ValueError('unintended output change')
    revised = body.model_copy(deep=True)
    for item in revised.artifacts:
        if item.id in edits:
            item.content_base64 = base64.b64encode(artifacts[item.id]).decode('ascii')
    checked = verify_run(contract, revised)
    if checked['status'] == 'failed':
        raise ValueError('revised result fails contract')
    # The verified original computations are unchanged. Only their report projections differ.
    result = deepcopy(state['recheck_result'])
    result['transition'] = None
    for step in result['trace']:
        step['reused'] = step['node'] not in changed
        if not step['reused']:
            step.update(artifact_mismatch=False, mismatch=False)
    if config.objectives:
        declared = config.compile_objectives(graph)
        result['successors'] = declared.exposure(result['trace'])
        if result.pop('discovery', None):
            # A new output version cannot inherit the original consumers.
            result['discovery'] = dict(count=0, revised=True, truncated=False)
            for step in result['trace']:
                step['future_tasks'] = sum(step['node'] in keys for keys in declared.future.values())
    affected = set(changed)
    for node in dag.ordered(graph):
        if affected.intersection(node.depends_on):
            affected.add(node.id)
    lineage = dict(changed=changed, affected=[n.id for n in graph if n.id in affected],
                   reused=[s['node'] for s in result['trace'] if s['reused']])
    return revised, checked, result, lineage, set(edits)


async def _create_revision(db, row, record, body, capture, snapshot, principal, spent, limit, save_run):
    """Commit a new run only while the reviewed plan, session and observations still match."""
    task, state, contract = row['task_id'], row['state'], row['contract']
    doc = record['document']
    if row['revision'] != snapshot['revision'] or row['actor'] != principal.subject:
        return dict(reason='case_changed')
    if doc['exposure_increases'] or doc['verification']['failures']:
        return dict(reason='review_required')
    binding = await one(db, 'SELECT * FROM session_bindings WHERE task_id=? AND session_id=?',
                        (task, row['session_id']))
    if not binding or binding['runtime_active'] == 0 or (
            'admin' not in principal.roles and binding['principal'] != principal.subject):
        return dict(reason='session_changed')
    for req in contract.verification.requirements:
        if req.session_id:
            other = await one(db, 'SELECT * FROM session_bindings WHERE task_id=? AND session_id=?',
                              (task, req.session_id))
            if not other or other['runtime_active'] == 0 or other['principal'] != binding['principal']:
                return dict(reason='session_changed')
    review = await one(db, """SELECT document FROM planning_records WHERE task_id=? AND kind='review'
        AND json_extract(document,'$.candidate_id')=? ORDER BY at DESC,rowid DESC LIMIT 1""",
        (task, doc['candidate_id']))
    if not review or not json.loads(review['document'])['feasible']:
        return dict(reason='plan_changed')
    if await one(db, """SELECT 1 FROM planning_records WHERE task_id=? AND kind='run_review'
        AND json_extract(document,'$.run_id')=?""", (task, record['id'])):
        return dict(reason='already_reviewed')
    if state.get('resolution') or state.get('answers') or state.get('semantic'):
        return dict(reason='review_started')
    policy = contract.verification
    now = time.time()
    if (not capture or any(fact_condition(s, state['facts'].get(s.id), now) != 'ok'
                           for s in policy.requirements)):
        return dict(reason='evidence_changed')
    if route_case(policy, state, now=now)['action'] in ('blocked', 'human_authorization', 'configure', 'revise'):
        return dict(reason='review_required')
    feedback = live.feedback(state['recheck_result'])
    changed = feedback['artifact_nodes']
    if feedback['hub_nodes'] or not changed:
        return dict(reason='unconfirmed_difference')
    if spent + len(changed) > limit:
        return dict(reason='cost_limit')
    try:
        revised, checked, result, lineage, edits = revise(contract, body, state, capture, changed)
    except live.INVALID_EVIDENCE:
        return dict(reason='revision_failed', cost=len(changed))
    lineage['parent_run_id'] = record['id']
    revision = dict(baseline=capture['baseline'], facts=state['facts'], recovery=state['recovery'],
                    result=result, lineage=lineage)
    child = await save_run(db, revised, checked, revision)
    return dict(reason='corrected', cost=len(changed), **lineage, run_id=child['id'],
                verification_id=child['document']['verification_id'],
                artifacts=[a.model_dump() for a in revised.artifacts if a.id in edits])


async def _finish(db, row, outcome, attempts, spent, actor):
    status = {'corrected': 'revised', 'checked_match': 'unchanged'}.get(outcome['reason'], 'human')
    files = outcome.pop('artifacts', [])
    summary = dict(status=status, attempts=attempts, spent=spent, **outcome)
    row['state']['repair'] = summary
    await verification.save_case(db, row, row['state'])
    await verification.audit(db, row['task_id'], row['id'], 'repair', actor, summary)
    return dict(**summary, artifacts=files)


async def automate(store, hub, record, body, contract, principal, save_run):
    """Called once after original submission. No bytes stored beyond this request."""
    limits = contract.verification.recheck.repair
    task, case_id = record['task_id'], record['document']['verification_id']
    attempts = spent = 0
    outcome = dict(reason='attempt_limit')
    try:
        for round_id in range(limits.max_attempts + 1):
            if round_id:
                if spent >= limits.max_cost:
                    outcome = dict(reason='cost_limit')
                    break
                attempts += 1
                spent += 1
            capture = {}
            current = await verification.collect(store, hub, task, case_id, principal.subject,
                                                 capture=capture if round_id else None)
            snapshot = current['trusted_state']
            advice = snapshot['feedback']['advice']
            gaps = snapshot['gaps']
            if gaps:
                facts = current['state']['facts']
                if all(g['reason'] == 'missing' and facts.get(g['id'], {}).get('value', {}).get(
                        'error_code') in ('E_EVIDENCE_UNAVAILABLE', 'E_EVIDENCE_TIMEOUT') for g in gaps):
                    continue
                outcome = dict(reason='evidence_changed')
                break
            if advice != 'revise_artifact':
                outcome = dict(reason=advice)
                break
            if not round_id:
                continue  # Always obtain a second, fresh read immediately before revision.
            async with transaction(store, write=True) as db:
                row = await verification.load_case(db, task, case_id)
                outcome = await _create_revision(db, row, record, body, capture, current, principal,
                                                 spent, limits.max_cost, save_run)
                spent += outcome.pop('cost', 0)
                # The child, parent link and audit event commit together.
                return await _finish(db, row, outcome, attempts, spent, principal.subject)
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        outcome = dict(reason='review_required')
    async with transaction(store, write=True) as db:
        row = await verification.load_case(db, task, case_id)
        return await _finish(db, row, outcome, attempts, spent, principal.subject)
