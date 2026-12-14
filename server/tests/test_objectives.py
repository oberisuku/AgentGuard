"""D10-B multi-objective selection, dependency exposure and paired reproduction."""
import base64
from io import StringIO
from itertools import combinations
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import dependencies as dag, live_recheck as live, objectives, recheck
from app.planning import Contract
from experiments import successors
from test_live_recheck import contract, fixture, submit
from test_planning import EXEC, api, create, evidence
from test_verification import request


def configured(budget=1):
    data = contract(budget)
    data['verification']['recheck'].update(calibration={'source': [6, 2, 6]}, evidence_ratio=100,
        objectives=dict(completion=1, propagation=1, future=1, successors=[
            dict(id='billing', inputs=['rows']),
            dict(id='invoice', inputs=['rows'], after=['billing']),
            dict(id='ledger', after=['billing', 'invoice'], inputs=['report'])]))
    return data


@pytest.mark.parametrize('invalid', [
    [dict(id='x', inputs=['rows']), dict(id='x', inputs=['total'])],
    [dict(id='x', inputs=['missing'])], [dict(id='x', inputs=['owner'])],
    [dict(id='x', inputs=['owners'])], [dict(id='x', inputs=['total', 'total'])],
    [dict(id='x', after=['z'])], [dict(id='x', after=['x'])],
    [dict(id='y', inputs=['rows'], after=['x']), dict(id='x', after=['y'])],
    [dict(id='x')], [dict(id=' ', inputs=['rows'])], []])
def test_invalid_dependencies(invalid):
    data = configured()
    data['verification']['recheck']['objectives']['successors'] = invalid
    with pytest.raises(ValidationError):
        Contract(**data)


@pytest.mark.parametrize('change', [
    dict(future=-1), dict(propagation=True), dict(completion=0, propagation=0, future=0),
    dict(completion=1001), dict(future=1.5)])
def test_explicit_objectives_and_calibration(change):
    data = configured()
    cfg = data['verification']['recheck']
    cfg['objectives'].update(change)
    with pytest.raises(ValidationError):
        Contract(**data)


def test_no_unfitted_fallback():
    data = configured()
    cfg = data['verification']['recheck']
    del cfg['calibration'], cfg['evidence_ratio']
    with pytest.raises(ValidationError):
        Contract(**data)


def test_joint_clean_probability_matches_exhaustive_conditioning():
    counts = (1, 3, 2, 7, 4, 2)
    for t in range(5):
        for h in range(t + 1):
            expected = [0] * (6 - t)
            total = 0
            for n, weight in enumerate(counts):
                patterns = list(combinations(range(5), n))
                for wrong in patterns:
                    if len(set(wrong) & set(range(t))) == h:
                        total += weight / len(patterns)
                        for k in range(6 - t):
                            if not set(wrong) & set(range(t, t + k)):
                                expected[k] += weight / len(patterns)
            q = objectives.clean_probabilities(counts, t, h)
            assert q == pytest.approx([x / total for x in expected])
            assert 1 - q[1] == pytest.approx(recheck.risk(counts, t, h))


def test_followup_dependencies_affect_selection_and_repeated_paths_count_once():
    data = configured()
    policy = Contract(**data).verification
    cfg = policy.recheck
    obj = cfg.compile_objectives(policy.dependency_graph)
    assert obj.future['ledger'] == {'rows', 'total'}
    assert obj.future['invoice'] == {'rows'}
    nodes = [recheck.Node(k, 'src', 'src', 1) for k in ('total', 'rows')]
    args = (nodes, dict(total=2, rows=1), {('src', 2): (7, 3, 7)}, 1, 'adaptive', lambda _: False)
    assert recheck.schedule(*args, seed='x')[0]['node'] == 'total'
    trace = recheck.schedule(*args, seed='x', objectives=obj)
    assert trace[0]['node'] == 'rows' and trace[0]['future_tasks'] == 3
    assert obj.exposure(trace) == dict(total=3, divergent=[], unchecked=['ledger'])
    cfg.objectives.future = 0
    local = cfg.compile_objectives(policy.dependency_graph)
    assert recheck.schedule(*args, seed='x', objectives=local)[0]['node'] == 'total'


def test_budget_replanning_per_batch_and_costs():
    nodes = [recheck.Node(k, k[0], 'batch', 1) for k in ('a1', 'a2', 'b1', 'b2')]
    keys = frozenset(n.key for n in nodes)
    obj = objectives.Objectives(keys, {k: {k} for k in keys}, {}, (0.5, 0.5, 0))
    def trial(hit):
        return recheck.schedule(nodes, dict.fromkeys(keys, 1), {('batch', 2): (30, 1, 30)},
                                2, 'adaptive', lambda _: hit, seed='x', objectives=obj)
    assert [s['node'] for s in trial(True)] == ['a1', 'a2']
    assert [s['node'] for s in trial(False)] == ['a1', 'b1']
    assert [s['planned'] for s in trial(True)] == [2, 1]
    nodes[0] = recheck.Node('a1', 'a', 'batch', 3)
    assert all(s['node'] != 'a1' for s in trial(True))
    assert sum(s['cost'] for s in trial(False)) <= 2


def test_api_exposure_state_and_repeat_collection(api, monkeypatch):
    fixture(monkeypatch)
    _, case = submit(api, configured(), b'{"total":12.5,"rows":1}')
    first = request(api, case, '/collect', {}, headers=EXEC)['trusted_state']
    result = first['recheck']
    assert result['spent'] == 1 and result['trace'][0]['node'] == 'rows'
    assert result['successors'] == dict(total=3, divergent=['billing', 'invoice', 'ledger'], unchecked=['ledger'])
    assert first['feedback']['advice'] == 'revise_artifact'
    assert 'billing' not in json.dumps(first['feedback'])
    assert request(api, case, '/collect', {}, headers=EXEC)['trusted_state']['recheck'] == result


def test_sales_example_changes_selection_with_one_check():
    folder = Path(__file__).resolve().parents[1] / 'examples/planning/recovery'
    contract = Contract.model_validate_json((folder / 'contract-successors.json').read_bytes())
    raw = (folder / 'sales.csv').read_bytes()
    assert contract.inputs[0].sha256 == dag.digest(raw)
    policy = contract.verification
    graph, cfg = policy.dependency_graph, policy.recheck
    nodes, sources, impact = live.prepare(graph, cfg)
    report = (folder / 'report-successors.json').read_bytes()
    claims = live.claims(cfg, {'report': report})
    kinds = {n.id: n.kind for n in graph}
    model = {('sales', 2): tuple(n + 1 for n in cfg.calibration['sales'])}

    def verify(key):
        exact = live.replay(sources[key], kinds[key], {'sales': raw})
        return dag.fingerprint(str(exact)) != claims[key]

    args = (nodes, impact, model, cfg.budget, 'adaptive', verify)
    before, = recheck.schedule(*args, seed='sales')
    assert before['node'] == '销售合计' and not before['mismatch']
    obj = cfg.compile_objectives(graph)
    selected, = recheck.schedule(*args, seed='sales', objectives=obj)
    assert selected['node'] == '产品条数' and selected['mismatch']
    assert obj.exposure([selected]) == dict(total=3, divergent=['产品分组', '分批核对', '补货计划'],
                                              unchecked=['补货计划'])


def test_sales_example_repair_retains_unchecked_successor(api, monkeypatch):
    folder = Path(__file__).resolve().parents[1] / 'examples/planning/recovery'
    raw = (folder / 'sales.csv').read_bytes()
    fixture(monkeypatch)[0] = raw
    data = json.loads((folder / 'contract-successors.json').read_bytes())
    data['verification']['requirements'][0]['path'] = '/fixture/source.csv'
    data['verification']['escalation_owners'] = ['admin']
    plan = json.loads((folder / 'candidate.json').read_bytes())
    plan['contract_id'] = create(api, 'contracts', data)['id']
    candidate = create(api, 'candidates', plan, EXEC)['id']
    create(api, 'reviews', dict(candidate_id=candidate, feasible=True, reason='Reviewed'))
    report = (folder / 'report-successors.json').read_bytes()
    body = dict(candidate_id=candidate, initial_state_sha256=data['initial_state_sha256'],
                inputs=[evidence('sales', raw)], artifacts=[evidence('report', report)],
                verification_session_id='chat')
    result = create(api, 'runs', body, EXEC)['repair']
    assert result['status'] == 'revised' and result['changed'] == ['产品条数']
    assert base64.b64decode(result['artifacts'][0]['content_base64']) == report.replace(b'"rows":1', b'"rows":2')
    snapshot = request(api, result['verification_id'])['trusted_state']
    assert snapshot['feedback']['advice'] == 'partial_match'
    assert snapshot['recheck']['successors'] == dict(total=3, divergent=[], unchecked=['补货计划'])


def test_scored_exposure_distinguishes_masked_rollups():
    tasks = successors.workflow('inventory')
    expected = {k: 3 for t in tasks for k in t.get('inputs', ())}
    assert successors.affected(tasks, expected, expected) == []
    assert successors.affected(tasks, {**expected, 'A.median': 2}, expected) == ['A', 'left', 'plan']
    assert successors.affected(tasks, {**expected, 'west': 2}, expected) == ['left', 'plan']


def test_paired_replay_and_trace_budget():
    file = StringIO()
    successors.run(7, 1, 5, stream=file)
    rows = list(map(json.loads, file.getvalue().splitlines()))
    assert len(rows) == 45
    for row in rows:
        for result in row['arms'].values():
            assert len(set(x['node'] for x in result['trace'])) == row['budget']
            assert result['counts']['exposed'] == len(set(result['affected']))
            if row['budget'] == 16:
                assert not result['wrong'] and not result['affected']
            if row['budget'] == 0:
                assert result['output'] == row['initial']


def test_publication_reproduces_d09_and_new_arms():
    summary = successors.run()
    folder = Path(__file__).resolve().parents[1] / 'web'
    assert (folder / 'successor_results.js').read_text(encoding='utf8') == successors.web_module(summary)
    previous = json.loads((folder / 'ablation_results.js').read_text(encoding='utf8').split(' = ')[1].strip(';\n'))
    for name, group in summary['workloads'].items():
        existing = previous['workloads'][name]
        assert group['manifest'] == existing['manifest']
        for b, arms in group['metrics'].items():
            for key in ('checks', 'wrong', 'propagated', 'correct', 'switches', 'found'):
                assert arms['baseline'][key] == existing['metrics'][b]['full'][key]
            for score in arms.values():
                assert score['checks'] == int(b) * summary['cases']
                assert score['exposed'] == score['local'] + score['region'] + score['plan']
            if b in ('0', '16'):
                assert arms['future']['wins'] == arms['future']['losses'] == 0
