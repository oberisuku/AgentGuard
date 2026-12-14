"""Append-only planning versions and operator attestations. No execution grants."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import Field

from . import agent_delivery as delivery, cascade, lineage
from .auth import allow_message_body
from .permission_reviews import one, transaction
from .planning import (Candidate, Contract, Grant, Model, Run, Weights, compare, exposure,
                       feasibility, score, sensitivity, verify_run)


class PlanReview(Model):
    candidate_id: str = Field(min_length=1, max_length=64)
    feasible: bool
    reason: str = Field(min_length=1, max_length=3000)


class PairLabel(Model):
    left: str = Field(min_length=1, max_length=64)
    right: str = Field(min_length=1, max_length=64)
    preferred: Literal['left', 'right', 'tie']
    split: Literal['calibration', 'holdout']
    reason: str = Field(min_length=1, max_length=3000)


class Comparison(Model):
    contract_id: str = Field(min_length=1, max_length=64)
    profile_id: str | None = Field(default=None, max_length=64)
    perturbation: float = Field(default=0.2, gt=0, le=0.5)


class Estimate(Model):
    candidate: Candidate
    profile_id: str = Field(min_length=1, max_length=64)


class RunReview(Model):
    run_id: str = Field(min_length=1, max_length=64)
    scores: dict[str, int] = Field(default_factory=dict, max_length=32)
    attest_input_execution: Literal[True]
    attest_initial_state: Literal[True]
    attest_evidence: Literal[True]
    reason: str = Field(min_length=1, max_length=3000)


def build_planning_router(get_store, authenticate):
    router = APIRouter()

    @asynccontextmanager
    async def records(task_id, *, write=False):
        async with transaction(get_store(), write=write) as db:
            if not await one(db, 'SELECT task_id FROM tasks WHERE task_id=?', (task_id,)):
                raise HTTPException(404, 'E_TASK_NOT_FOUND')
            await db.execute('''CREATE TABLE IF NOT EXISTS planning_records (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, kind TEXT NOT NULL,
                document TEXT NOT NULL, digest TEXT NOT NULL, actor TEXT NOT NULL, at REAL NOT NULL)''')
            await db.execute('CREATE INDEX IF NOT EXISTS planning_task ON planning_records(task_id,at)')
            await db.execute('''CREATE TABLE IF NOT EXISTS planning_cases (
                task_id TEXT NOT NULL, case_id TEXT NOT NULL, split TEXT NOT NULL,
                PRIMARY KEY(task_id,case_id))''')
            yield db

    async def add(db, task_id, kind, document, actor):
        if 'reason' in document and not document['reason'].strip():
            raise HTTPException(422, 'E_PLAN_INVALID')
        count = await one(db, 'SELECT COUNT(*) AS n FROM planning_records WHERE task_id=?', (task_id,))
        if count['n'] >= 1000:
            raise HTTPException(409, 'E_PLAN_RECORD_LIMIT')
        payload = json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False)
        record = dict(id=uuid.uuid4().hex, task_id=task_id, kind=kind, document=document,
                      digest=hashlib.sha256(payload.encode()).hexdigest(), actor=actor, at=time.time())
        await db.execute('INSERT INTO planning_records VALUES(?,?,?,?,?,?,?)', (
            record['id'], task_id, kind, payload, record['digest'], actor, record['at']))
        return record

    async def load(db, task_id, record_id, kind):
        row = await one(db, 'SELECT * FROM planning_records WHERE id=? AND task_id=? AND kind=?',
                        (record_id, task_id, kind))
        if row is None:
            raise HTTPException(404, 'E_PLAN_NOT_FOUND')
        row['document'] = json.loads(row['document'])
        return row

    async def all_records(db, task_id):
        async with db.execute('SELECT * FROM planning_records WHERE task_id=? ORDER BY at,id', (task_id,)) as cursor:
            rows = [dict(row) async for row in cursor]
        for row in rows:
            row['document'] = json.loads(row['document'])
        return rows

    async def candidate(db, task_id, candidate_id):
        row = await load(db, task_id, candidate_id, 'candidate')
        plan = Candidate.model_validate(row['document'])
        contract = await load(db, task_id, plan.contract_id, 'contract')
        return row, plan, Contract.model_validate(contract['document'])

    def checked(function, *args):
        try:
            return function(*args)
        except ValueError as exc:
            code = str(exc)
            raise HTTPException(422, code if code.startswith('E_PLAN_') else 'E_PLAN_INVALID') from None

    async def authorize_proposal(task_id, token):
        principal = authenticate(token, roles=('admin', 'exec'))
        if 'admin' not in principal.roles:
            async with transaction(get_store()) as db:
                binding = await one(db, '''SELECT session_id FROM session_bindings
                    WHERE task_id=? AND principal=? LIMIT 1''', (task_id, principal.subject))
            if not binding:
                raise HTTPException(403, 'E_SESSION_SCOPE')
        return principal

    def profile_model(row):
        return Weights.model_validate({key: value for key, value in row['document'].items() if key != 'calibration_status'})

    @router.get('/planning/tasks')
    async def tasks(x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        async with transaction(get_store()) as db:
            async with db.execute('SELECT task_id,goal FROM tasks ORDER BY created_at DESC LIMIT 200') as cur:
                return {'items': [dict(row) async for row in cur]}

    @router.get('/tasks/{task_id}/planning')
    async def state(task_id: str, x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        async with records(task_id) as db:
            return {'items': await all_records(db, task_id)}

    @router.get('/tasks/{task_id}/planning/runs/{run_id}/dependencies')
    async def dependencies(task_id: str, run_id: str, x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        if not allow_message_body.get():
            raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
        async with records(task_id) as db:
            result = await lineage.discover(db, task_id, run_id)
            if result is None:
                raise HTTPException(404, 'E_PLAN_NOT_FOUND')
            return result

    @router.get('/tasks/{task_id}/planning/runs/{run_id}/recovery')
    async def recovery_plan(task_id: str, run_id: str, x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        if not allow_message_body.get():
            raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
        async with records(task_id) as db:
            return await cascade.preview(db, task_id, run_id)

    @router.post('/tasks/{task_id}/planning/runs/{run_id}/recovery')
    async def recovery_preview(task_id: str, run_id: str, body: cascade.Recovery,
                               x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        if not allow_message_body.get():
            raise HTTPException(403, 'E_SPACE_BODY_DISABLED')
        async with records(task_id, write=True) as db:
            result = await cascade.preview(db, task_id, run_id, body)
            from .verification_api import audit
            await audit(db, task_id, None, 'recovery_preview', principal.subject,
                        dict(run_id=run_id, snapshot=result['snapshot'], tasks=len(result['steps'])))
            return result

    @router.post('/tasks/{task_id}/planning/contracts', status_code=201)
    async def contract(task_id: str, body: Contract, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        if body.verification and any(item.source == 'operation' and item.expected_states is None
                                     for item in body.verification.requirements):
            raise HTTPException(422, 'E_VERIFY_EXPECTED_STATES')
        async with records(task_id, write=True) as db:
            if body.verification and body.verification.shadow_profile_id:
                from .verification_api import schema, shadow_profile
                await schema(db)
                profile = await shadow_profile(db, task_id, body.verification.shadow_profile_id)
                if not profile or profile.get('impact') != body.verification.impact:
                    raise HTTPException(422, 'E_SHADOW_PROFILE')
            return await add(db, task_id, 'contract', body.model_dump(), principal.subject)

    @router.get('/tasks/{task_id}/planning/context')
    async def planner_context(task_id: str, x_agentguard_token: str | None = Header(None)):
        await authorize_proposal(task_id, x_agentguard_token)
        async with records(task_id) as db:
            rows = await all_records(db, task_id)
            return dict(contracts=[dict(id=row['id'], digest=row['digest'], document=row['document'])
                                   for row in rows if row['kind'] == 'contract'],
                        profiles=[dict(id=row['id'], digest=row['digest'], weights=row['document']['weights'],
                                       calibration_status=row['document']['calibration_status'])
                                  for row in rows if row['kind'] == 'weights'])

    @router.post('/tasks/{task_id}/planning/estimates')
    async def estimate(task_id: str, body: Estimate, x_agentguard_token: str | None = Header(None)):
        await authorize_proposal(task_id, x_agentguard_token)
        async with records(task_id) as db:
            contract = Contract.model_validate((await load(db, task_id, body.candidate.contract_id, 'contract'))['document'])
            weights = profile_model(await load(db, task_id, body.profile_id, 'weights'))
            errors = feasibility(contract, body.candidate)
            return dict(checks=errors, requires_feasibility_review=True,
                        prediction=checked(score, contract, body.candidate, weights) if not errors else None)

    @router.post('/tasks/{task_id}/planning/candidates', status_code=201)
    async def propose(task_id: str, body: Candidate, x_agentguard_token: str | None = Header(None)):
        principal = await authorize_proposal(task_id, x_agentguard_token)
        async with records(task_id, write=True) as db:
            contract = Contract.model_validate((await load(db, task_id, body.contract_id, 'contract'))['document'])
            proposals = [row for row in await all_records(db, task_id)
                         if row['kind'] == 'candidate' and row['document']['contract_id'] == body.contract_id]
            if len(proposals) >= 16:
                raise HTTPException(409, 'E_PLAN_CANDIDATE_LIMIT')
            errors = feasibility(contract, body)
            if errors:
                raise HTTPException(422, {'code': 'E_PLAN_INFEASIBLE', 'checks': errors})
            return await add(db, task_id, 'candidate', body.model_dump(), principal.subject)

    @router.post('/tasks/{task_id}/planning/reviews', status_code=201)
    async def review(task_id: str, body: PlanReview, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with records(task_id, write=True) as db:
            await candidate(db, task_id, body.candidate_id)
            return await add(db, task_id, 'review', body.model_dump(), principal.subject)

    @router.post('/tasks/{task_id}/planning/labels', status_code=201)
    async def label(task_id: str, body: PairLabel, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with records(task_id, write=True) as db:
            _, left, contract = await candidate(db, task_id, body.left)
            _, right, _ = await candidate(db, task_id, body.right)
            if body.left == body.right or left.contract_id != right.contract_id:
                raise HTTPException(422, 'E_PLAN_PAIR')
            rows = await all_records(db, task_id)
            reviews = {row['document']['candidate_id']: row['document']['feasible'] for row in rows if row['kind'] == 'review'}
            if not reviews.get(body.left) or not reviews.get(body.right):
                raise HTTPException(409, 'E_PLAN_REVIEW_REQUIRED')
            case = await one(db, 'SELECT split FROM planning_cases WHERE task_id=? AND case_id=?', (task_id, contract.case_id))
            if case and case['split'] != body.split:
                raise HTTPException(409, 'E_PLAN_SPLIT')
            await db.execute('INSERT OR IGNORE INTO planning_cases VALUES(?,?,?)', (task_id, contract.case_id, body.split))
            if any(row['kind'] == 'label' and row['actor'] == principal.subject
                   and {row['document']['left'], row['document']['right']} == {body.left, body.right} for row in rows):
                raise HTTPException(409, 'E_PLAN_LABEL_EXISTS')
            return await add(db, task_id, 'label', dict(**body.model_dump(), case_id=contract.case_id), principal.subject)

    @router.post('/tasks/{task_id}/planning/weights', status_code=201)
    async def profile(task_id: str, body: Weights, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with records(task_id, write=True) as db:
            if len(set(body.calibration_label_ids)) != len(body.calibration_label_ids):
                raise HTTPException(422, 'E_PLAN_INVALID')
            for label_id in body.calibration_label_ids:
                label = await load(db, task_id, label_id, 'label')
                if label['document']['split'] != 'calibration':
                    raise HTTPException(409, 'E_PLAN_HOLDOUT_LEAK')
                for key in ('left', 'right'):
                    _, plan, contract = await candidate(db, task_id, label['document'][key])
                    checked(score, contract, plan, body)
            return await add(db, task_id, 'weights', dict(**body.model_dump(),
                calibration_status='human_calibrated' if body.calibration_label_ids else 'draft'), principal.subject)

    @router.post('/tasks/{task_id}/planning/compare')
    async def comparison(task_id: str, body: Comparison, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        async with records(task_id, write=True) as db:
            contract = Contract.model_validate((await load(db, task_id, body.contract_id, 'contract'))['document'])
            rows = await all_records(db, task_id)
            reviews = {row['document']['candidate_id']: row['document'] for row in rows if row['kind'] == 'review'}
            proposals = {row['id']: Candidate.model_validate(row['document']) for row in rows
                         if row['kind'] == 'candidate' and row['document']['contract_id'] == body.contract_id}
            plans = {key: value for key, value in proposals.items() if reviews.get(key, {}).get('feasible')}
            weights_row = await load(db, task_id, body.profile_id, 'weights') if body.profile_id else None
            weights = profile_model(weights_row) if weights_row else None
            result = checked(compare, contract, plans, weights)
            result.update(excluded=[key for key in proposals if key not in plans], profile_id=body.profile_id,
                          calibration_status=weights_row['document']['calibration_status'] if weights_row else None)
            if weights:
                result['sensitivity'] = checked(sensitivity, contract, plans, weights, body.perturbation)
            accepted = {row['document']['run_id'] for row in rows if row['kind'] == 'run_review' and row['document']['status'] == 'accepted'}
            result['accepted_runs'] = {key: [row['id'] for row in rows if row['kind'] == 'run'
                and row['document']['candidate_id'] == key and row['id'] in accepted] for key in proposals}
            result['run_costs'] = {}
            for row in rows:
                if row['kind'] != 'run' or row['document']['candidate_id'] not in proposals or row['document']['actual_grants'] is None:
                    continue
                plan = proposals[row['document']['candidate_id']].model_copy(update={
                    'grants': [Grant.model_validate(item) for item in row['document']['actual_grants']]})
                try:
                    result['run_costs'][row['id']] = dict(source='reported_manifest', reviewed=row['id'] in accepted,
                        **score(contract, plan, weights)) if weights else dict(source='reported_manifest')
                except ValueError:
                    result['run_costs'][row['id']] = dict(source='reported_manifest', error='E_PLAN_WEIGHT_MISSING')
            result['contract_equivalent_candidates'] = [key for key, runs in result['accepted_runs'].items() if runs]
            if len(result['contract_equivalent_candidates']) < 2:
                result['contract_equivalent_candidates'] = []
            await add(db, task_id, 'comparison', dict(request=body.model_dump(), result=result), principal.subject)
            return result

    @router.get('/tasks/{task_id}/planning/validation/{profile_id}')
    async def validation(task_id: str, profile_id: str, x_agentguard_token: str | None = Header(None)):
        authenticate(x_agentguard_token)
        async with records(task_id) as db:
            weights = profile_model(await load(db, task_id, profile_id, 'weights'))
            rows = await all_records(db, task_id)
            labels = [row for row in rows if row['kind'] == 'label']
            results = []
            for row in labels:
                item = row['document']
                _, left, contract = await candidate(db, task_id, item['left'])
                _, right, _ = await candidate(db, task_id, item['right'])
                try:
                    outcome = compare(contract, {'left': left, 'right': right}, weights)['preferred']
                    prediction = outcome[0] if len(outcome) == 1 else 'tie'
                    results.append(dict(label_id=row['id'], case_id=item['case_id'], split=item['split'],
                                        prediction=prediction, agrees=prediction == item['preferred']))
                except ValueError:
                    results.append(dict(label_id=row['id'], case_id=item['case_id'], split=item['split'], error='E_PLAN_WEIGHT_MISSING'))
            metrics, utility = {}, {}
            contracts = {row['id']: row['document'] for row in rows if row['kind'] == 'contract'}
            runs = {row['id']: row['document'] for row in rows if row['kind'] == 'run'}
            for split in ('calibration', 'holdout'):
                subset = [row for row in results if row['split'] == split]
                scored = [row for row in subset if 'agrees' in row]
                cases = {row['case_id'] for row in scored}
                agreement = sum(sum(row['agrees'] for row in scored if row['case_id'] == case)
                                / sum(row['case_id'] == case for row in scored) for case in cases)
                metrics[split] = dict(labels=len(subset), scored=len(scored), cases=len(cases), case_agreement=agreement / len(cases) if cases else None)
                all_cases = {row['document']['case_id'] for row in labels if row['document']['split'] == split}
                cohort = {key: run for key, run in runs.items() if contracts[run['contract_id']]['case_id'] in all_cases}
                reviews = {row['document']['run_id']: row['document'] for row in rows
                           if row['kind'] == 'run_review' and row['document']['run_id'] in cohort}
                accepted = sum(row['status'] == 'accepted' for row in reviews.values())
                failed = sum(run['verification']['status'] == 'failed' or reviews.get(key, {}).get('status') == 'rejected'
                             for key, run in cohort.items())
                utility[split] = dict(total_runs=len(cohort), reviewed_runs=len(reviews), accepted_runs=accepted,
                    failed_runs=failed, pending_runs=len(cohort) - accepted - failed,
                    acceptance_rate=accepted / len(cohort) if cohort else None)
            return {'profile_id': profile_id, 'metrics': metrics, 'utility': utility, 'items': results}

    @router.post('/tasks/{task_id}/planning/runs', status_code=201)
    async def run(task_id: str, body: Run, x_agentguard_token: str | None = Header(None)):
        principal = await authorize_proposal(task_id, x_agentguard_token)
        return await submit_run(task_id, body, principal)

    async def submit_run(task_id, body, principal, handoff=None, feedback=None):

        async def save_run(db, submitted, checked_result, revision=None):
            document = dict(candidate_id=submitted.candidate_id, contract_id=plan.contract_id,
                initial_state_sha256=submitted.initial_state_sha256, verification=checked_result,
                exposure_increases=deviations, actual_grants=[item.model_dump() for item in submitted.actual_grants]
                if submitted.actual_grants is not None else None)
            if revision:
                document['repair'] = revision['lineage']
            if handoff:
                document['delivery'] = dict(parent_run_id=handoff.parent_run_id,
                    changed=[item['node_id'] for item in feedback.get('fields', [])])
            record = await add(db, task_id, 'run', document, principal.subject)
            if contract.verification:
                from .verification_api import create_case
                case_id = await create_case(db, task_id, record['id'], plan.contract_id, contract, submitted,
                    principal.subject, admin='admin' in principal.roles, revision=revision)
                record['document']['verification_id'] = case_id
                payload = json.dumps(record['document'], sort_keys=True, ensure_ascii=False, allow_nan=False)
                record['digest'] = hashlib.sha256(payload.encode()).hexdigest()
                await db.execute('UPDATE planning_records SET document=?,digest=? WHERE id=?', (payload, record['digest'], record['id']))
            return record

        async with records(task_id, write=True) as db:
            _, plan, contract = await candidate(db, task_id, body.candidate_id)
            if contract.delivery:
                delivery.require(handoff, 'E_DELIVERY_HOST_REQUIRED')
                await delivery.check_binding(db, task_id, body.candidate_id, plan, contract,
                                             handoff.session_id, principal.subject)
                parent = await delivery.latest(db, task_id, body.candidate_id)
                delivery.require((parent and parent['id']) == handoff.parent_run_id)
                delivery.require(await delivery.receipt(db, task_id, contract, parent) == feedback)
            reviews = [row for row in await all_records(db, task_id) if row['kind'] == 'review' and row['document']['candidate_id'] == body.candidate_id]
            if not reviews or not reviews[-1]['document']['feasible']:
                raise HTTPException(409, 'E_PLAN_REVIEW_REQUIRED')
            result = checked(verify_run, contract, body)
            predicted = exposure(contract, plan.grants)
            observed = exposure(contract, body.actual_grants) if body.actual_grants is not None else None
            deviations = [dict(unit_id=key[0], operation=key[1], predicted_seconds=predicted.get(key, 0), reported_seconds=value)
                          for key, value in (observed or {}).items() if value > predicted.get(key, 0)]
            record = await save_run(db, body, result)
        if contract.verification and contract.verification.recheck and contract.verification.recheck.repair:
            from .main import get_hub
            from .repair import automate
            record['repair'] = await automate(get_store(), get_hub(), record, body, contract, principal, save_run)
        return record

    async def execution_context(db, task_id, body, principal):
        _, plan, contract = await candidate(db, task_id, body.candidate_id)
        await delivery.check_binding(db, task_id, body.candidate_id, plan, contract,
                                     body.session_id, principal.subject)
        row = await delivery.latest(db, task_id, body.candidate_id)
        return contract, row, await delivery.receipt(db, task_id, contract, row)

    def execution_principal(token):
        principal = authenticate(token, roles=('exec',))
        if 'admin' in principal.roles or not allow_message_body.get():
            raise HTTPException(403, 'E_DELIVERY_EXEC_REQUIRED')
        return principal

    @router.get('/tasks/{task_id}/planning/delivery')
    async def delivery_status(task_id: str, candidate_id: str = Query(pattern='^[0-9a-f]{32}$'),
                              session_id: str = Query(min_length=1, max_length=200),
                              x_agentguard_token: str | None = Header(None)):
        principal = execution_principal(x_agentguard_token)
        async with records(task_id) as db:
            body = delivery.Submission.model_validate(dict(candidate_id=candidate_id, session_id=session_id))
            _, _, status = await execution_context(db, task_id, body, principal)
            return status

    @router.post('/tasks/{task_id}/planning/delivery')
    async def deliver(task_id: str, body: delivery.Submission, x_agentguard_token: str | None = Header(None)):
        from .main import get_hub
        from .verification_api import collect
        principal = execution_principal(x_agentguard_token)
        async with records(task_id) as db:
            contract, parent, feedback = await execution_context(db, task_id, body, principal)
            if parent and parent['document']['delivery']['parent_run_id'] == body.parent_run_id:
                return feedback  # A lost response must not create another run.
            delivery.require((parent and parent['id']) == body.parent_run_id
                             and feedback['stage'] in ('write_draft', 'revise_fields'))
        actual = await delivery.capture(get_store(), get_hub(), task_id, contract, principal.subject,
                                        body, parent, feedback)
        record = await submit_run(task_id, actual, principal, body, feedback)
        await collect(get_store(), get_hub(), task_id, record['document']['verification_id'], principal.subject)
        async with records(task_id) as db:
            _, _, status = await execution_context(db, task_id, body, principal)
            return status

    @router.post('/tasks/{task_id}/planning/run-reviews', status_code=201)
    async def accept_run(task_id: str, body: RunReview, x_agentguard_token: str | None = Header(None)):
        principal = authenticate(x_agentguard_token)
        from .verification_api import require_ready
        from .main import get_hub
        verification = await require_ready(get_store(), get_hub(), task_id, body.run_id, principal.subject)
        async with records(task_id, write=True) as db:
            run_row = await load(db, task_id, body.run_id, 'run')
            if any(row['kind'] == 'run_review' and row['document']['run_id'] == body.run_id for row in await all_records(db, task_id)):
                raise HTTPException(409, 'E_PLAN_ALREADY_REVIEWED')
            doc = run_row['document']
            if doc.get('delivery'):
                _, approved, bound = await candidate(db, task_id, doc['candidate_id'])
                await delivery.check_binding(db, task_id, doc['candidate_id'], approved, bound,
                                             bound.delivery.session_id, run_row['actor'])
                active = await delivery.latest(db, task_id, doc['candidate_id'])
                delivery.require(verification and active['id'] == body.run_id)
            if verification:
                current = await one(db, 'SELECT revision FROM verification_cases WHERE id=?', (verification['id'],))
                if current is None or current['revision'] != verification['revision']:
                    raise HTTPException(409, 'E_VERIFY_CHANGED')
            contract = Contract.model_validate((await load(db, task_id, doc['contract_id'], 'contract'))['document'])
            manual = {item.id: item for item in contract.criteria if item.kind == 'manual'}
            if set(body.scores) != set(manual) or any(type(value) is not int or not 1 <= value <= 5 for value in body.scores.values()):
                raise HTTPException(422, 'E_PLAN_RUBRIC')
            status = 'accepted' if doc['verification']['status'] != 'failed' and all(
                body.scores[key] >= item.minimum_score for key, item in manual.items()) else 'rejected'
            review = dict(**body.model_dump(), status=status,
                          independent_reviewer=principal.subject != run_row['actor'])
            if status == 'accepted' and verification:
                review['lineage'] = lineage.capture(contract, verification)
            return await add(db, task_id, 'run_review', review, principal.subject)

    return router
