"""D05-B selection, evidence isolation, accounting and reproducible portal data."""
import io
import json
from pathlib import Path

import pytest

from app import recheck as plan
from experiments import recheck as lab


def test_distinct_report_impact_through_diamond():
    assert plan.impacts(['x'], {'a': ['x'], 'b': ['x'], 'c': ['a', 'b']}) == {'x': 3}
    assert lab.IMPACT['A.material'] == 4
    assert lab.IMPACT['B.service'] == 2
    for report in [{'a': ['b']}, {'a': ['x', 'a']}, {'x': ['x']}, {'a': []}]:
        with pytest.raises(ValueError):
            plan.impacts(['x'], report)


def test_posterior_matches_enumerated_two_item_batches():
    counts = plan.fit([('a', 2, 0), ('a', 2, 2)])[('a', 2)]
    assert counts == (2, 1, 2)
    assert plan.risk(counts, 0, 0) == .5
    assert plan.risk(counts, 1, 1) == .8
    assert plan.risk(counts, 1, 0) == .2
    # A known tendency toward one isolated error should reverse this effect.
    assert plan.risk((1, 10, 1), 1, 1) < plan.risk((1, 10, 1), 1, 0)


def test_first_observation_changes_only_same_batch_and_reorders_checks():
    nodes = [plan.Node(key, key[0], 'c', 1) for key in ('A1', 'A2', 'B1', 'B2')]
    model = {('c', 2): (2, 1, 2)}

    def run(hit, strategy='adaptive'):
        return plan.schedule(nodes, dict.fromkeys(('A1', 'A2', 'B1', 'B2'), 1), model,
                             2, strategy, lambda key: hit and key == 'A1', seed='1')

    mismatch, clean, frozen = run(True), run(False), run(False, 'frozen')
    assert mismatch[0]['risk_before'] == clean[0]['risk_before'] == .5
    assert mismatch[1]['node'] == 'A2' and mismatch[1]['risk_before'] == .8
    assert clean[1]['node'] == 'B1' and clean[1]['risk_before'] == .5
    assert frozen[1]['node'] == 'A2' and frozen[1]['risk_before'] == .5


@pytest.mark.parametrize('strategy', plan.STRATEGIES)
def test_only_chosen_nodes_access_raw_inputs(monkeypatch, strategy):
    case = lab.make_case(7, 'test', 'cluster', 1)
    initial = case.initial.copy()
    model = lab.calibrate(7, 2)
    original = lab.independent_sum
    seen = []

    def observe(files, key):
        seen.append(key)
        return original(files, key)

    monkeypatch.setattr(lab, 'independent_sum', observe)
    for budget in lab.BUDGETS:
        seen.clear()
        trace, output = lab.replay(case.nodes, case.files, case.initial, model, strategy, budget, 'order')
        assert seen == [step['node'] for step in trace]
        assert len(seen) == len(set(seen))
        left = budget
        for step in trace:
            left -= step['cost']
            assert step['left'] == left >= 0
        assert all(n.cost > left for n in case.nodes if n.key not in seen)
        assert case.initial == initial
        if budget == 0:
            assert not trace and output != lab.oracle(case.expected)
        if budget == 48:
            assert len(trace) == 16 and output == lab.oracle(case.expected)
            assert sum(s['mismatch'] for s in trace) == 3


def test_invalid_scheduler_data_does_not_issue_checks():
    node = plan.Node('x', 't', 'c', 1)
    for nodes, budget, model in [([node], 3, {}), ([node, node], 1, {}), ([node], -1, {}),
                                 ([plan.Node('x', 't', 'c', 0)], 1, {})]:
        with pytest.raises(ValueError):
            plan.schedule(nodes, {'x': 1}, model, budget, 'adaptive', lambda _: pytest.fail(), seed='x')
    with pytest.raises(ValueError):
        plan.schedule([node], {'x': 1}, {}, 1, 'fixed', lambda _: None, seed='x')


def test_calibration_and_test_are_separate_and_artifacts_pair_all_arms(monkeypatch):
    original = lab.make_case
    calls = []

    def capture(seed, split, scenario, index):
        calls.append((split, scenario, index))
        return original(seed, split, scenario, index)

    monkeypatch.setattr(lab, 'make_case', capture)
    output = io.StringIO()
    summary = lab.run(71, 2, 3, stream=output)
    assert len(set(calls)) == len(calls) == 13
    assert all(split == 'calibration' for split, *_ in calls[:3])
    assert all(split == 'test' for split, *_ in calls[3:])
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    assert len(records) == summary['cases'] == 10
    assert lab.dag.fingerprint([r['digest'] for r in records]) == summary['manifest']
    for record in records:
        for budget in lab.BUDGETS:
            arms = record['results'][str(budget)]
            assert set(arms) == set(plan.STRATEGIES)
            for arm in arms.values():
                assert arm['counts']['spent'] == sum(x['cost'] for x in arm['trace']) <= budget
                assert arm['counts']['errors'] == sum(v != record['expected'][k]
                                                       for k, v in record['initial'].items())
    assert lab.run(71, 2, 3) == summary
    assert lab.run(72, 2, 3)['manifest'] != summary['manifest']


def test_published_sweep_matches_engine():
    summary = lab.run()
    web = Path(__file__).resolve().parents[1] / 'web' / 'recheck_results.js'
    assert web.read_text(encoding='utf8') == lab.web_module(summary)
    for strategy in plan.STRATEGIES:
        overall = summary['metrics']['all']
        assert overall['0'][strategy]['propagation'] == 1
        assert overall['48'][strategy]['detection'] == 1
        assert overall['48'][strategy]['wrong_cells'] == 0
        for key, arms in overall.items():
            row = arms[strategy]
            assert row['false_positives'] == 0
            assert row['errors'] == overall['0']['random']['errors']
            assert row['spent'] <= row['cases'] * int(key)
            clean = summary['metrics']['clean'][key][strategy]
            assert clean['detection'] is None and clean['propagation'] is None
            assert clean['wrong_cells'] == 0
