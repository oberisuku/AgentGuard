"""D06 sequential evidence, feedback isolation and paired replay checks."""
from collections import Counter
import io
import json
import math
from pathlib import Path

import pytest

from app import drift
from app.recheck import Node
from experiments import drift as experiment
from experiments import recheck as lab


MODEL = {('a', 1): (9, 1), ('b', 1): (1, 9)}
NODES = [Node('n', 'one', 'a', 1)]
HIT = dict(node='n', batch='one', mismatch=True)
MISS = dict(HIT, mismatch=False)


def test_pool_preserves_batch_sizes_and_smooths_once():
    model = {**MODEL, ('a', 2): (1, 2, 4)}
    assert drift.pool(model) == {('a', 1): (9, 9), ('b', 1): (9, 9), ('a', 2): (1, 2, 4)}
    for invalid in ({}, {('a', 1): (1,)}, {('b', 1): (0, 2)}):
        with pytest.raises(ValueError):
            drift.pool(invalid)


def test_likelihood_conditions_on_observations_in_same_batch():
    nodes = [Node(key, 'one', 'a', 1) for key in ['n', 'm']]
    model = {('a', 2): (9, 1, 2), ('b', 2): (1, 9, 2)}
    trace = [HIT, dict(MISS, node='m')]
    # The ordered pair (hit, miss) can arise only from exactly one error.
    expected = math.log((9 / 21) / (1 / 12))
    assert drift.log_ratio(nodes, trace, model, drift.pool(model)) == pytest.approx(expected)
    assert drift.log_ratio(nodes, trace[::-1], model, drift.pool(model)) == pytest.approx(expected)


def test_switch_is_delayed_until_next_task_and_recovery_needs_fresh_evidence():
    guard = drift.DriftGuard(MODEL, evidence_ratio=10)
    first = guard.observe(NODES, [HIT])
    assert first['accumulated'] == pytest.approx(math.log(5))
    assert guard.observe(NODES, [])['accumulated'] == first['accumulated']
    second = guard.observe(NODES, [HIT])
    assert second['mode'] == 'adaptive' and second['next_mode'] == 'pooled'
    assert guard.score == 0
    for _ in range(3):
        assert guard.observe(NODES, [MISS])['next_mode'] == 'pooled'
    assert guard.observe(NODES, [MISS])['next_mode'] == 'adaptive'
    assert guard.score == 0


def test_unselected_checks_and_scoring_labels_cannot_change_switch():
    trial = experiment.Experiment(MODEL, 2)
    # No counterfactual arm, case id, phase or ground truth supplied.
    state = trial.advance(NODES, {'adaptive': {'trace': [dict(HIT, risk_before=0.99)]}})
    assert state['next_mode'] == 'pooled'
    state = trial.advance(NODES, {'pooled': {'trace': [MISS]}})
    assert state['observed'] == 1 and state['mode'] == 'pooled'


@pytest.mark.parametrize('trace', [[HIT, HIT], [dict(HIT, batch='wrong')],
                                   [dict(HIT, node='other')], [dict(HIT, mismatch=None)]])
def test_invalid_observation_does_not_change_state(trace):
    guard = drift.DriftGuard(MODEL, evidence_ratio=100)
    guard.observe(NODES, [HIT])
    before = guard.mode, guard.score
    with pytest.raises(ValueError):
        guard.observe(NODES, trace)
    assert before == (guard.mode, guard.score)


def test_threshold_validation():
    for invalid in (0, 1, -1, math.inf, math.nan):
        with pytest.raises(ValueError):
            drift.DriftGuard(MODEL, evidence_ratio=invalid)


def test_sequential_replay_using_only_paid_checks_matches_paired_experiment():
    stream = io.StringIO()
    seed, size, training = 19, 7, 12
    summary = experiment.run(seed, size, training, stream=stream)
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert len(rows) == 4 * size * len(lab.BUDGETS)
    for name in experiment.STREAMS:
        manifest = []
        guard = drift.DriftGuard(lab.calibrate(seed, training), evidence_ratio=10)
        counts = {phase: Counter() for phase in experiment.PHASES}
        for row in rows:
            if name not in row['decisions'] or row['budget'] != 12:
                continue
            manifest.append(row['digest'])
            _, split, scenario, index = row['case_id'].split('/')
            case = lab.make_case(seed, split, scenario, int(index))
            model = guard.historical if guard.mode == 'adaptive' else guard.pooled
            trace, output = lab.replay(case.nodes, case.files, case.initial, model, 'adaptive', 12, '')
            assert sum(s['cost'] for s in trace) <= 12
            assert guard.observe(case.nodes, trace) == row['decisions'][name]['10']
            counts[row['phase']].update(lab.score(case, trace, output))
        assert len(manifest) == 3 * size
        assert lab.dag.fingerprint(manifest) == summary['manifest'][name]
        for phase, totals in counts.items():
            assert summary['streams'][name]['12']['10']['metrics'][phase]['guarded'] == lab.metrics(totals)


def test_publication_matches_d05_inputs_and_guarded_sweep():
    summary = experiment.run()
    web = Path(__file__).resolve().parents[1] / 'web' / 'drift_results.js'
    assert web.read_text(encoding='utf8') == experiment.web_module(summary)
    reversal = summary['streams']['reversal']
    assert not reversal['0']['100']['events']
    assert not summary['streams']['stable']['12']['100']['events']
    trial = reversal['12']['100']
    assert [(e['task'], e['next_mode']) for e in trial['events']] == [(63, 'pooled'), (142, 'adaptive')]
    assert trial['pooled_tasks'] == dict(before=0, during=57, after=22)
    assert trial['metrics']['during']['adaptive']['detected'] == 93
    assert trial['metrics']['during']['guarded']['detected'] == 144
    for budgets in summary['streams'].values():
        for budget, variants in budgets.items():
            for run in variants.values():
                for phase, arms in run['metrics'].items():
                    assert len({(r['errors'], r['affected'], r['cases']) for r in arms.values()}) == 1
                    for row in arms.values():
                        assert row['spent'] <= row['cases'] * int(budget)
                        if budget == '48':
                            assert row['wrong_cells'] == 0
                        if budget == '0':
                            assert row['checks'] == 0 and not run['events']
