"""Bounded evidence collection, independent model checks and authenticated decisions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid

from fastapi import APIRouter, Header, HTTPException
from pydantic import Field

from . import live_recheck
from .auth import allow_message_body
from .dependencies import digest, pin, recover, seed
from .permission import PermissionService
from .permission_reviews import one, transaction
from .planning import Contract, Model, decode, inspect_artifact, pointer
from .shadow import ShadowProfile, compare as shadow_compare, estimate
from .verification import (Calibration, calibration_metrics, configured_verifier,
                           fact_condition, fingerprint, route_case, scrub, trusted_state)


async def schema(db):
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_recheck_streams (
        task_id TEXT NOT NULL, contract_id TEXT NOT NULL, session_id TEXT NOT NULL,
        actor TEXT NOT NULL, mode TEXT NOT NULL, score REAL NOT NULL,
        PRIMARY KEY(task_id,contract_id,session_id,actor))''')
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_cases (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
        contract_id TEXT NOT NULL, session_id TEXT NOT NULL, actor TEXT NOT NULL,
        revision INTEGER NOT NULL, document TEXT NOT NULL)''')
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_audit (
        id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, case_id TEXT,
        action TEXT NOT NULL, actor TEXT NOT NULL, at REAL NOT NULL, document TEXT NOT NULL)''')
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_profiles (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, document TEXT NOT NULL, actor TEXT NOT NULL)''')
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_shadow_profiles (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, actor TEXT NOT NULL,
        document TEXT NOT NULL, estimates TEXT NOT NULL)''')
    await db.execute('''CREATE TABLE IF NOT EXISTS verification_splits (
        task_id TEXT NOT NULL, case_id TEXT NOT NULL, split TEXT NOT NULL, PRIMARY KEY(task_id,case_id))''')


async def audit(db, task, case, action, actor, data):
    await db.execute('INSERT INTO verification_audit(task_id,case_id,action,actor,at,document) VALUES(?,?,?,?,?,?)',
                     (task, case, action, actor, time.time(), json.dumps(data, ensure_ascii=False, allow_nan=False)))


async def create_case(db, task, run_id, contract_id, contract, run, actor, *, admin=False, revision=None):
    if not allow_message_body.get():
        raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
    await schema(db)
    binding = await one(db, 'SELECT * FROM session_bindings WHERE session_id=? AND task_id=?',
                        (run.verification_session_id, task))
    if not binding or binding.get('runtime_active') == 0 or not admin and binding.get('principal') != actor:
        raise HTTPException(422, 'E_VERIFY_SESSION')
    claim = ''
    if contract.verification.semantic_artifact_id:
        spec = next(item for item in contract.artifacts if item.id == contract.verification.semantic_artifact_id)
        raw = decode(run.artifacts)[spec.id]
        try:
            if spec.format == 'json':
                selected = pointer(inspect_artifact(spec, raw), contract.verification.claim_pointer)
                claim = selected if isinstance(selected, str) else json.dumps(selected, ensure_ascii=False)
            elif spec.format in ('text', 'markdown'):
                claim = raw.decode('utf-8-sig')
        except (ValueError, KeyError, TypeError, IndexError, UnicodeError, RecursionError):
            pass
        if len(claim) > 8192:
            claim = ''  # Never silently verify a truncated claim.
    case_id = uuid.uuid4().hex
    state = dict(facts={}, supplements=0, model_calls=0, answers={}, claim=scrub(claim),
                 claim_digest=hashlib.sha256(claim.encode()).hexdigest(), semantic=None)
    created = dict(run_id=run_id, contract_id=contract_id)
    if contract.verification.recheck:
        try:
            state['recheck_claims'] = live_recheck.claims(contract.verification.recheck, decode(run.artifacts))
        except live_recheck.INVALID_EVIDENCE:
            state['recheck_claims'] = {}
    if contract.verification.dependency_graph:
        state['dependency_baseline'] = (revision['baseline'] if revision else seed(contract, decode(run.inputs)))
        created['dependency_anchors'] = pin(contract.verification.dependency_graph,
            state['dependency_baseline'], (task, case_id, run_id, contract_id))
    if revision:
        # Reuse just verified observations. Human answers, model verdicts and approvals are run-specific.
        state.update(facts=revision['facts'], recovery=revision['recovery'],
                     recheck_result=revision['result'])
        created['repair'] = revision['lineage']
    await db.execute('INSERT INTO verification_cases VALUES(?,?,?,?,?,?,0,?)',
        (case_id, task, run_id, contract_id, run.verification_session_id, actor,
         json.dumps(state, ensure_ascii=False)))
    await view(db, await load_case(db, task, case_id),
               event=('created', actor, created))
    return case_id


async def load_case(db, task, case_id):
    await schema(db)
    row = await one(db, 'SELECT * FROM verification_cases WHERE id=? AND task_id=?', (case_id, task))
    if not row:
        raise HTTPException(404, 'E_VERIFY_NOT_FOUND')
    record = await one(db, "SELECT document FROM planning_records WHERE id=? AND task_id=? AND kind='contract'",
                       (row['contract_id'], task))
    if not record:
        raise HTTPException(404, 'E_PLAN_NOT_FOUND')
    row['state'] = json.loads(row.pop('document'))
    row['contract'] = Contract.model_validate_json(record['document'])
    return row


async def save_case(db, row, state):
    result = await db.execute('UPDATE verification_cases SET document=?,revision=revision+1 WHERE id=? AND revision=?',
        (json.dumps(state, ensure_ascii=False, allow_nan=False), row['id'], row['revision']))
    if result.rowcount != 1:
        raise HTTPException(409, 'E_VERIFY_CHANGED')


async def calibrated(db, row, model):
    policy = row['contract'].verification
    semantic = row['state'].get('semantic') or {}
    if (not policy.calibration_profile_id or not model or semantic.get('model') != model
            or model == policy.generation_model):
        return False
    profile = await one(db, 'SELECT document FROM verification_profiles WHERE id=? AND task_id=?',
                        (policy.calibration_profile_id, row['task_id']))
    if not profile:
        return False
    profile = json.loads(profile['document'])
    return profile['model'] == model and profile['impact'] == policy.impact and profile['evaluation']['usable']


async def shadow_profile(db, task, profile_id):
    if not profile_id:
        return None
    row = await one(db, 'SELECT estimates FROM verification_shadow_profiles WHERE task_id=? AND id=?',
                    (task, profile_id))
    if not row:
        return None
    try:
        data = json.loads(row['estimates'])
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get('groups'), dict) else None


async def register_splits(db, task, labels):
    for label in labels:
        previous = await one(db, 'SELECT split FROM verification_splits WHERE task_id=? AND case_id=?',
                             (task, label.case_id))
        if previous and previous['split'] != label.split:
            raise HTTPException(409, 'E_PLAN_SPLIT')
        await db.execute('INSERT OR IGNORE INTO verification_splits VALUES(?,?,?)',
                         (task, label.case_id, label.split))


async def view(db, row, *, event=None):
    verifier = configured_verifier()
    now = time.time()
    decision = route_case(row['contract'].verification, row['state'], now=now,
                          calibrated=await calibrated(db, row, verifier.model if verifier else None))
    if decision['action'] == 'model' and (not verifier or verifier.model == row['contract'].verification.generation_model):
        decision = {**decision, 'action': 'human', 'reason': '尚无与生成模型隔离的可用验证器，须由责任人复核'}
    run = await one(db, "SELECT document FROM planning_records WHERE id=? AND task_id=? AND kind='run'",
                    (row['run_id'], row['task_id']))
    failed = not run or json.loads(run['document'])['verification']['status'] == 'failed'
    if failed:
        decision = dict(action='revise', reason='实际输入、格式或确定性验收检查失败，须先修订产物')
    snapshot = trusted_state(row['contract'].verification, row['state'], now=now)
    snapshot.update(task_id=row['task_id'], run_id=row['run_id'], contract_id=row['contract_id'],
                    revision=row['revision'], action=decision['action'])
    state = row['state'].copy()
    state.pop('dependency_baseline', None)
    recovery = state.pop('recovery', None)
    claims = state.pop('recheck_claims', None)
    result = state.pop('recheck_result', None)
    unavailable = state.pop('recheck_unavailable', False)
    config = row['contract'].verification.recheck
    if config:
        if not config.budget:
            advisory = dict(advisory_only=True, advice='no_budget')
        elif not claims:
            advisory = dict(advisory_only=True, advice='invalid_report_field')
        elif snapshot['gaps'] or not recovery or recovery['mode'] != 'selective':
            advisory = dict(advisory_only=True, advice='wait_for_evidence')
        elif unavailable or not result:
            advisory = dict(advisory_only=True, advice='unavailable')
        else:
            advisory = live_recheck.feedback(result)
            snapshot['recheck'] = result
        snapshot['feedback'] = advisory
        if (decision['action'] == 'ready' and (
                row['contract'].delivery and advisory['advice'] != 'checked_match'
                or config.repair and advisory['advice'] not in ('checked_match', 'partial_match'))):
            decision = dict(action='revise', reason='本次运行的独立复验未通过，请核对差异或验收修订版。')
            snapshot['action'] = decision['action']
    if row['contract'].verification.dependency_graph:
        if failed or any(gap['reason'] != 'changed' for gap in snapshot['gaps']):
            recovery = dict(mode='strict', reason='verification_required', nodes=[])
        elif recovery and any(n.get('status') == 'reused' and n.get('integrity') != 'verified'
                              for n in recovery['nodes']):
            # Pre-D05 snapshots did not check the cached result itself.
            recovery = dict(mode='strict', reason='legacy_snapshot', nodes=[])
        snapshot['recovery'] = recovery or dict(mode='strict', reason='not_collected', nodes=[])
    profile_id = row['contract'].verification.shadow_profile_id
    estimates = await shadow_profile(db, row['task_id'], profile_id)
    model = verifier.model if verifier and state.get('claim') and any(
        f['value'].get('text') for f in state['facts'].values()) else None
    try:
        shadow = shadow_compare(snapshot, profile_id, estimates, model=model)
    except (ValueError, ArithmeticError, KeyError, TypeError, AttributeError):
        # An unreadable research version cannot prevent a normal verification transition.
        shadow = dict(mode='shadow', reason='profile_mismatch', profile_id=profile_id,
                      rule_action=decision['action'], revision=row['revision'], recommendation=None, agrees=None)
    if event:
        action, actor, document = event
        await audit(db, row['task_id'], row['id'], action, actor, {**document, 'shadow': shadow})
    async with db.execute('SELECT action,actor,at,document FROM verification_audit WHERE task_id=? AND case_id=? ORDER BY id DESC LIMIT 100',
                          (row['task_id'], row['id'])) as cursor:
        history = [dict(item) async for item in cursor]
    for item in history:
        item['document'] = json.loads(item['document'])
        item['document'].pop('dependency_anchors', None)
    return dict(id=row['id'], run_id=row['run_id'], session_id=row['session_id'], revision=row['revision'],
                policy=row['contract'].verification.model_dump(), state=state, decision=decision,
                trusted_state=snapshot, shadow=shadow, history=history)


def operation_status(evidence):
    """Reconcile permission attempts and terminal reports in Hub commit order."""
    states, permission, pending, conflict = set(), None, False, False
    for item in evidence:
        if item['segment'] == 'permission':
            permission, pending = item['state'], True
        elif item['segment'] == 'execution':
            states.add(item['state'])
            if permission in ('ask', 'deny') and item['state'] in ('success', 'fail'):
                conflict = True
            pending = False
    consistent = not (pending or conflict) and len(states) == 1 and 'unknown' not in states
    return ('ok' if consistent else 'conflict'), sorted(states)


async def collect(store, hub, task, case_id, actor, *, recheck=False, capture=None):
    if not allow_message_body.get():
        raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
    async with transaction(store, write=True) as db:
        row = await load_case(db, task, case_id)
        state = row['state']
        binding = await one(db, 'SELECT * FROM session_bindings WHERE session_id=? AND task_id=?', (row['session_id'], task))
        if not binding or binding.get('runtime_active') == 0:
            raise HTTPException(409, 'E_VERIFY_SESSION')
        if state.get('collecting', {}).get('deadline', 0) > time.time():
            raise HTTPException(409, 'E_VERIFY_CHANGED')
        if not recheck and state['supplements'] >= row['contract'].verification.max_supplements:
            raise HTTPException(409, 'E_VERIFY_BUDGET')
        attempt = uuid.uuid4().hex
        state['collecting'] = dict(id=attempt, deadline=time.time() + 120)
        state.pop('recovery', None)
        previous = state['facts'].copy()
        for requirement in row['contract'].verification.requirements:
            if requirement.source != 'review':
                state['facts'][requirement.id] = dict(source=requirement.source, status='missing', at=time.time(),
                                                     value={'reason': 'awaiting_source'})
        if not recheck:
            state['supplements'] += 1
        await save_case(db, row, state)
    policy, state = row['contract'].verification, row['state']
    facts, raw_files = {}, {}
    for spec in policy.requirements:
        if spec.source == 'review':
            continue
        value, status = {}, 'missing'
        source_session = spec.session_id or row['session_id']
        source_binding = await store.get_binding(source_session)
        if (not source_binding or source_binding['task_id'] != task
                or source_binding.get('principal') != binding.get('principal')
                or source_binding.get('runtime_active') == 0):
            facts[spec.id] = dict(source=spec.source, status='forbidden', at=time.time(), value={'error_code': 'E_SESSION_SCOPE'})
            continue
        if spec.source == 'file':
            permission = await PermissionService(store).check('read', spec.path, source_session,
                strict=True, legacy_fallback=False, unbound_policy='deny', permit_request=False)
            if permission.decision != 'allow':
                status = 'authorization' if permission.decision == 'ask' else 'forbidden'
                value = dict(decision=permission.decision, basis=permission.basis)
            else:
                reply = await hub.query_file_evidence(spec.agent, source_session, spec.path, spec.include_text)
                if reply.get('ok'):
                    value, status = reply['evidence'], 'ok'
                    if not value['exists']:
                        status = 'missing'
                    expected = next((item.sha256 for item in row['contract'].inputs if item.id == spec.input_id), None)
                    if expected and value['exists'] and value.get('sha256') != expected:
                        status = 'conflict'
                    if value.get('text') is not None:
                        if policy.dependency_graph:
                            try:
                                raw = value['text'].encode('utf-8')
                            except UnicodeEncodeError:
                                raw = None
                            if raw is None or digest(raw) != value.get('sha256') or len(raw) != value.get('bytes'):
                                facts[spec.id] = dict(source='file', status='conflict', at=time.time(),
                                                      value={'error_code': 'E_EVIDENCE_INVALID'})
                                continue
                            raw_files[spec.id] = raw
                        value['text'] = scrub(value['text'])
                else:
                    value = {'error_code': reply.get('error_code', 'E_EVIDENCE_UNAVAILABLE')}
        elif spec.source == 'authorization':
            decision = await PermissionService(store).check(spec.operation, spec.path, source_session,
                strict=True, legacy_fallback=False, unbound_policy='deny', permit_request=True)
            status = {'allow': 'ok', 'ask': 'authorization', 'deny': 'forbidden'}[decision.decision]
            value = dict(decision=decision.decision, basis=decision.basis, authorization_id=decision.authorization_id)
        elif spec.source == 'operation':
            async with transaction(store) as db:
                async with db.execute('SELECT event_id,segment,state,target,digest FROM operation_evidence '
                        'WHERE session_id=? AND operation_id=? AND task_id=? ORDER BY event_id', (source_session, spec.operation_id, task)) as cursor:
                    evidence = [dict(item) async for item in cursor]
            status, states = operation_status(evidence)
            value = dict(operation_id=spec.operation_id, evidence=evidence[-16:], states=states)
        facts[spec.id] = dict(source=spec.source, status=status, value=value, at=time.time())
    async with transaction(store, write=True) as db:
        latest = await load_case(db, task, case_id)
        if latest['state'].get('collecting', {}).get('id') != attempt:
            raise HTTPException(409, 'E_VERIFY_CHANGED')
        latest['state']['facts'].update(facts)
        latest['state'].pop('collecting', None)
        recovery = None
        recheck_audit = None
        if policy.dependency_graph:
            observed = latest['state']['facts']
            now = time.time()
            if any(fact_condition(spec, observed.get(spec.id), now) not in ('ok', 'changed')
                   for spec in policy.requirements):
                recovery = dict(mode='strict', reason='verification_required', nodes=[])
            else:
                # The creation record can be older than the history display window.
                created = await one(db, """SELECT document FROM verification_audit
                    WHERE task_id=? AND case_id=? AND action='created' ORDER BY id LIMIT 1""",
                    (task, case_id))
                anchors = json.loads(created['document']).get('dependency_anchors') if created else None
                baseline = {} if capture is not None else None
                recovery = recover(policy, latest['state'].get('dependency_baseline'), facts, raw_files,
                    verified=baseline,
                    anchors=anchors, scope=(task, case_id, latest['run_id'], latest['contract_id']))
                if (policy.recheck and recovery['mode'] == 'selective'
                        and all(fact_condition(spec, observed.get(spec.id), now) == 'ok'
                                for spec in policy.requirements)):
                    prior = latest['state'].get('recheck_result')
                    latest['state'].pop('recheck_unavailable', None)
                    try:
                        await live_recheck.observe(db, latest, raw_files, recovery)
                    except live_recheck.INVALID_EVIDENCE:
                        latest['state']['recheck_unavailable'] = True
                        recheck_audit = dict(advisory_only=True, advice='unavailable')
                    result = latest['state'].get('recheck_result')
                    if result:
                        if capture is not None:
                            capture.update(baseline=baseline, files=raw_files)
                        recheck_audit = dict(mode=result['mode'], spent=0 if prior else result['spent'],
                            reused=bool(prior), transition=None if prior else result['transition'],
                            **live_recheck.feedback(result))
            latest['state']['recovery'] = recovery
        await save_case(db, latest, latest['state'])
        changed = [key for key, fact in facts.items() if key in previous and
                   (previous[key]['status'] != fact['status'] or previous[key]['value'] != fact['value'])]
        summary = dict(facts={key: value['status'] for key, value in latest['state']['facts'].items()},
                       changed=changed, fingerprint=fingerprint(latest['state']['facts']))
        if recovery:
            summary['dependencies'] = {item['id']: item['status'] for item in recovery['nodes']}
            summary['integrity'] = {item['id']: item['integrity'] for item in recovery['nodes']
                                    if 'integrity' in item}
            summary['recovery_mode'] = recovery['mode']
            if recheck_audit:
                summary['recheck'] = recheck_audit
        updated = await load_case(db, task, case_id)
        return await view(db, updated, event=('recheck' if recheck else 'collect', actor, summary))


async def require_ready(store, hub, task, run_id, actor):
    async with transaction(store) as db:
        await schema(db)
        case = await one(db, """SELECT v.id, r.actor, r.document FROM verification_cases v
            JOIN planning_records r ON r.task_id=v.task_id AND r.id=v.run_id AND r.kind='run'
            WHERE v.task_id=? AND v.run_id=?""", (task, run_id))
        if case and json.loads(case['document']).get('delivery'):
            case['host_contract'] = (await load_case(db, task, case['id']))['contract']
        reviewed = await one(db, "SELECT 1 FROM planning_records WHERE task_id=? AND kind='run_review' AND json_extract(document,'$.run_id')=?",
                             (task, run_id))
    if not case or reviewed:
        return None
    result = await collect(store, hub, task, case['id'], actor, recheck=True)
    if (result['policy'].get('recheck') or {}).get('repair'):
        advice = result['trusted_state']['feedback']['advice']
        if advice not in ('checked_match', 'partial_match') and not result['trusted_state']['gaps']:
            raise HTTPException(409, {'code': 'E_REPAIR_REQUIRED', 'case_id': case['id'], 'advice': advice})
    if result['decision']['action'] != 'ready':
        raise HTTPException(409, {'code': 'E_VERIFY_REQUIRED', 'case_id': case['id'], 'decision': result['decision']})
    if case.get('host_contract'):
        from .agent_delivery import check_final_files
        await check_final_files(store, hub, task, case['host_contract'], case['actor'], json.loads(case['document']))
    return result


class ReviewedFact(Model):
    evidence_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=8192)
    reference: str = Field(min_length=1, max_length=1000)
    attest_source: bool


class HumanDecision(Model):
    question_id: str = Field(default='__review__', max_length=100)
    option: str = Field(default='', max_length=200)
    outcome: str = Field(pattern=r'^(approve|reject|revise)$')
    reason: str = Field(min_length=1, max_length=3000)
    attest_current_artifact: bool


def build_verification_router(get_store, authenticate, get_hub):
    router = APIRouter()

    async def authorize(task, token, *, human=False, case_id=None):
        principal = authenticate(token, roles=('admin',) if human else ('admin', 'exec'))
        if not allow_message_body.get():
            raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
        store = get_store()
        if not await store.get_task(task):
            raise HTTPException(404, 'E_TASK_NOT_FOUND')
        if 'admin' not in principal.roles:
            async with transaction(store) as db:
                if not await one(db, 'SELECT 1 FROM session_bindings WHERE task_id=? AND principal=?', (task, principal.subject)):
                    raise HTTPException(403, 'E_SESSION_SCOPE')
            if case_id:
                async with transaction(store) as db:
                    row = await load_case(db, task, case_id)
                    binding = await one(db, 'SELECT principal FROM session_bindings WHERE session_id=? AND task_id=?',
                                        (row['session_id'], task))
                    if not binding or binding['principal'] != principal.subject:
                        raise HTTPException(403, 'E_SESSION_SCOPE')
        return principal

    @router.get('/tasks/{task}/verification/cases/{case_id}')
    async def state(task: str, case_id: str, x_agentguard_token: str | None = Header(None)):
        await authorize(task, x_agentguard_token, case_id=case_id)
        async with transaction(get_store()) as db:
            return await view(db, await load_case(db, task, case_id))

    @router.get('/tasks/{task}/verification/cases/{case_id}/feedback')
    async def feedback(task: str, case_id: str, x_agentguard_token: str | None = Header(None)):
        current = await state(task, case_id, x_agentguard_token)
        data = current['trusted_state'].get('feedback', dict(advisory_only=True, advice='disabled'))
        if current['state'].get('repair') and data['advice'] != 'wait_for_evidence':
            result = current['state']['repair']
            data['repair'] = {k: result[k] for k in ('status', 'reason', 'run_id', 'verification_id') if k in result}
            if result['status'] == 'revised':
                data['advice'] = 'review_revision'
        return data

    @router.post('/tasks/{task}/verification/cases/{case_id}/collect')
    async def supplement(task: str, case_id: str, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, case_id=case_id)
        return await collect(get_store(), get_hub(), task, case_id, principal.subject)

    @router.post('/tasks/{task}/verification/cases/{case_id}/facts')
    async def fact(task: str, case_id: str, body: ReviewedFact, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, human=True, case_id=case_id)
        async with transaction(get_store(), write=True) as db:
            row = await load_case(db, task, case_id)
            policy = row['contract'].verification
            spec = next((item for item in policy.requirements if item.id == body.evidence_id and item.source == 'review'), None)
            if not spec or principal.subject not in policy.escalation_owners or not body.attest_source:
                raise HTTPException(403, 'E_VERIFY_OWNER')
            row['state']['facts'][spec.id] = dict(source='review', status='ok', at=time.time(), value={
                'text': scrub(body.text), 'reference': body.reference, 'reviewer': principal.subject})
            await save_case(db, row, row['state'])
            return await view(db, await load_case(db, task, case_id),
                              event=('reviewed_fact', principal.subject, dict(evidence_id=spec.id, reference=body.reference)))

    @router.post('/tasks/{task}/verification/cases/{case_id}/model')
    async def model(task: str, case_id: str, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, case_id=case_id)
        async with transaction(get_store(), write=True) as db:
            row = await load_case(db, task, case_id)
            snapshot = await view(db, row)
            if snapshot['decision']['action'] != 'model':
                raise HTTPException(409, 'E_VERIFY_NOT_MODEL')
            state, policy = row['state'], row['contract'].verification
            sources = {key: item['value']['text'] for key, item in state['facts'].items() if item['value'].get('text')}
            attempt_id, current = uuid.uuid4().hex, fingerprint(state['facts'])
            state['model_calls'] += 1
            state['semantic'] = dict(pending=True, fingerprint=current, attempt_id=attempt_id, started_at=time.time())
            await save_case(db, row, state)
            await audit(db, task, case_id, 'model_started', principal.subject,
                        {'attempt_id': attempt_id, 'fingerprint': current, 'question': policy.semantic_question})
        verifier = configured_verifier()
        try:
            if not verifier or verifier.model == policy.generation_model or not sources or not state['claim']:
                raise ValueError('verifier or complete evidence unavailable')
            result = await asyncio.wait_for(verifier.verify(policy.semantic_question, state['claim'], sources), timeout=12)
            from .verification import checked_semantics
            # Recheck even custom providers; claim text cannot serve as its own citation.
            result = checked_semantics({key: value for key, value in result.items() if key != 'citations_verified'}, sources)
            result['model'] = verifier.model
        except Exception as exc:
            result = dict(verdict='unclear', explanation='独立复核未得到可核实结论', citations=[],
                          citations_verified=False, unresolved=[type(exc).__name__], model=verifier.model if verifier else None)
        async with transaction(get_store(), write=True) as db:
            latest = await load_case(db, task, case_id)
            if latest['state'].get('semantic', {}).get('attempt_id') == attempt_id:
                result.update(fingerprint=current, attempt_id=attempt_id, stale=current != fingerprint(latest['state']['facts']))
                latest['state']['semantic'] = result
                await save_case(db, latest, latest['state'])
            return await view(db, await load_case(db, task, case_id),
                              event=('model_finished', principal.subject, {'attempt_id': attempt_id, **result}))

    @router.post('/tasks/{task}/verification/cases/{case_id}/decide')
    async def decide(task: str, case_id: str, body: HumanDecision, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, human=True, case_id=case_id)
        async with transaction(get_store(), write=True) as db:
            row = await load_case(db, task, case_id)
            policy = row['contract'].verification
            result = await view(db, row)
            if result['decision']['action'] != 'human' or not body.attest_current_artifact or not body.reason.strip():
                raise HTTPException(409, 'E_VERIFY_DECISION')
            is_question = bool(result['decision'].get('questions'))
            if result['decision'].get('missing'):
                raise HTTPException(409, 'E_VERIFY_REQUIRED')
            if is_question:
                question = next((item for item in policy.human_questions if item.id == body.question_id), None)
                if not question or principal.subject not in question.owners or body.option not in question.options:
                    raise HTTPException(403, 'E_VERIFY_OWNER')
            elif principal.subject not in policy.escalation_owners or body.question_id != '__review__':
                raise HTTPException(403, 'E_VERIFY_OWNER')
            answer = dict(**body.model_dump(), actor=principal.subject, fingerprint=fingerprint(row['state']['facts']))
            if is_question:
                row['state']['answers'][body.question_id] = answer
            else:
                row['state']['resolution'] = answer
            await save_case(db, row, row['state'])
            return await view(db, await load_case(db, task, case_id),
                              event=('human_decision', principal.subject, answer))

    @router.post('/tasks/{task}/verification/shadow-profiles', status_code=201)
    async def import_shadow(task: str, body: ShadowProfile, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, human=True)
        profile_id = uuid.uuid4().hex
        estimates = estimate(body)
        async with transaction(get_store(), write=True) as db:
            await schema(db)
            await register_splits(db, task, body.cases)
            await db.execute('INSERT INTO verification_shadow_profiles VALUES(?,?,?,?,?)',
                             (profile_id, task, principal.subject, body.model_dump_json(),
                              json.dumps(estimates, allow_nan=False)))
            await audit(db, task, None, 'shadow_profile', principal.subject,
                        dict(profile_id=profile_id, impact=body.impact, cases=len(body.cases)))
        return dict(id=profile_id, estimates=estimates)

    @router.get('/tasks/{task}/verification/shadow-profiles/{profile_id}')
    async def read_shadow(task: str, profile_id: str, x_agentguard_token: str | None = Header(None)):
        await authorize(task, x_agentguard_token, human=True)
        async with transaction(get_store()) as db:
            await schema(db)
            estimates = await shadow_profile(db, task, profile_id)
            if not estimates:
                raise HTTPException(404, 'E_SHADOW_PROFILE')
        return dict(id=profile_id, estimates=estimates)

    @router.post('/tasks/{task}/verification/calibrations', status_code=201)
    async def calibration(task: str, body: Calibration, x_agentguard_token: str | None = Header(None)):
        principal = await authorize(task, x_agentguard_token, human=True)
        profile_id = uuid.uuid4().hex
        document = dict(**body.model_dump(), evaluation=calibration_metrics(body))
        async with transaction(get_store(), write=True) as db:
            await schema(db)
            await register_splits(db, task, body.labels)
            await db.execute('INSERT INTO verification_profiles VALUES(?,?,?,?)',
                (profile_id, task, json.dumps(document, ensure_ascii=False), principal.subject))
            await audit(db, task, None, 'calibration', principal.subject,
                        {'profile_id': profile_id, 'evaluation': document['evaluation']})
        return dict(id=profile_id, **document)

    return router
