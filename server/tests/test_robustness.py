"""D04 reproducibility, split isolation, independent scoring and accounting."""
from dataclasses import asdict
import csv
import json
from pathlib import Path

import pytest

from experiments import robustness as lab


def test_all_cases_are_paired_and_reproducible(tmp_path):
    config = lab.Config(repeats=5)
    summary, trials, profile = lab.run(config)
    assert summary['reference'] is None
    assert summary['cases'] == 5 * len(lab.SCENARIOS)
    assert summary['benchmark_runs'] == len(trials) * 3
    ids = {row.case_id for row in profile.cases}
    assert len(ids) == 2 * len(lab.CHANGES) * config.repeats
    assert ids.isdisjoint({row['case_id'] for row in trials})
    assert len({t['input_digest'] for t in trials}) == len(trials)
    for trial in trials:
        assert set(trial['results']) == set(lab.STRATEGIES)
        for row in trial['results'].values():
            assert row['elapsed_ns'] > 0
            assert row['cost'] == row['queries'] + row['recomputed'] + row['discarded_computations']
            if trial['scenario'] in lab.STOPS:
                assert row['correct_stop'] and row['candidate'] is None
            else:
                assert row['candidate'] is not None
                assert row['recomputed'] + len(row['reused']) == lab.CALCULATIONS
    assert lab.web_module(summary) == lab.web_module(lab.run(config)[0])
    other = lab.make_trial(config.seed + 1, 'test', 'clean', 0)
    assert other.expected != trials[0]['expected']
    output = tmp_path / 'trial'
    lab.save(output, summary, trials, profile)
    assert json.loads((output / 'summary.json').read_text()) == summary
    assert lab.ShadowProfile.model_validate_json((output / 'pairs.json').read_bytes()) == profile
    rows = (output / 'trials.jsonl').read_text().splitlines()
    assert [json.loads(line) for line in rows] == trials
    with (output / 'metrics.csv').open(encoding='utf-8-sig') as stream:
        assert len(list(csv.DictReader(stream))) == 3 * (len(lab.SCENARIOS) + 1)
    with pytest.raises(FileExistsError):
        lab.save(output, summary, trials, profile)


def test_profile_labels_are_executed_not_assumed(monkeypatch):
    # Replace only the experiment's measured output to check that the profile follows it.
    original = lab.simulate
    def trial_with_bad_full(inputs, strategy, estimates=None):
        result = original(inputs, strategy, estimates)
        if strategy == 'full':
            result['candidate']['gross'] += 1
        return result
    monkeypatch.setattr(lab, 'simulate', trial_with_bad_full)
    profile, _ = lab.calibrate(lab.Config(repeats=2))
    assert all(case.residual_error['full'] for case in profile.cases)


@pytest.mark.parametrize('key,decisions', [
    ('clean', ['ready']), ('expired', ['collect', 'ready']), ('missing', ['collect', 'ready']),
    ('unavailable', ['collect', 'human']), ('approval', ['human_authorization']),
    ('forbidden', ['blocked']), ('conflict', ['reconcile']), ('failed', ['revise']),
    ('unknown', ['reconcile']),
])
def test_strategies_preserve_hard_rules(key, decisions):
    for strategy in lab.STRATEGIES:
        trial = lab.make_trial(42, 'test', key, 1)
        result = lab.simulate(trial.inputs, strategy)
        assert result['decisions'] == decisions
        if key in lab.STOPS:
            assert result['candidate'] is None and result['recomputed'] == 0


def test_oracle_separates_wrong_candidates_from_gate_errors():
    trial = lab.make_trial(7, 'test', 'amount', 0)
    result = lab.simulate(trial.inputs, 'full')
    assert result['candidate'] == trial.expected
    assert not lab.score(trial, result)['false_allow']
    result['decisions'] = ['ready']
    assert lab.score(trial, result)['false_allow']
    assert not lab.score(trial, result)['candidate_error']
    trial = lab.make_trial(7, 'test', 'silent_intermediate', 0)
    repaired = lab.simulate(trial.inputs, 'adaptive')
    assert repaired['candidate'] == trial.expected
    assert repaired['integrity']['gross'] == 'value_mismatch'
    assert repaired['recomputed'] == 1 and set(repaired['reused']) == {'refund', 'report', 'rows'}
    repaired['candidate']['gross'] += 1
    result = lab.score(trial, repaired)
    assert result['candidate_error'] and not result['false_allow']
    assert result['recommendation'] is None


def test_cost_sensitivity_and_abstention_never_change_test_inputs(monkeypatch):
    # Keep a 20% residual error in the calibration fixture to exercise both cost choices.
    original = lab.simulate
    def with_residual_error(inputs, strategy, estimates=None):
        result = original(inputs, strategy, estimates)
        if strategy == 'rules' and result['integrity']['gross'] == 'value_mismatch':
            result['candidate']['gross'] += 1
        return result
    monkeypatch.setattr(lab, 'simulate', with_residual_error)
    baseline = lab.Config(repeats=6)
    case = lab.make_trial(45, 'test', 'intermediate', 0)
    before = asdict(case)
    for loss, minimum, expected in [(40, 20, 'full'), (10, 20, 'selective'), (40, 31, None)]:
        config = lab.Config(seed=baseline.seed, repeats=baseline.repeats, loss_per_error=loss, minimum_cases=minimum)
        _, estimates = lab.calibrate(config)
        outcome = lab.simulate(case.inputs, 'adaptive', estimates)
        assert outcome['recommendation'] == expected
        assert outcome['candidate'] == case.expected
        if expected == 'full':
            assert outcome['discarded_computations'] > 0
        assert asdict(case) == before


def test_published_results_match_independent_run():
    summary, _, _ = lab.run(lab.Config())
    file = Path(__file__).resolve().parents[1] / 'web/experiment_results.js'
    assert file.read_text(encoding='utf8') == lab.web_module(summary)
    assert summary['reference']['all']['adaptive'] == dict(successes=240, total_cost=930)
    assert summary['reference']['silent_intermediate']['adaptive']['successes'] == 0
    assert summary['metrics']['silent_intermediate']['adaptive']['successes'] == 30
    assert summary['recommendations'] == dict(selective=150, none=300)
    for row in summary['metrics']['all'].values():
        assert row['successes'] == row['eligible'] == 270
        assert row['false_allow_rate'] == 0
        assert row['stop_accuracy'] == 1
    assert summary['metrics']['unknown']['full']['success_rate'] is None
    assert summary['metrics']['metadata']['rules']['reuse_rate'] == 1
    assert summary['metrics']['offsetting']['rules']['reuse_rate'] == 0.75
    assert summary['metrics']['multiple']['rules']['reuse_rate'] == 0.25


def test_d05_with_frozen_d04_estimates():
    archive = json.loads(Path(lab.__file__).with_name('d04_reference.json').read_bytes())
    results = []
    for scenario in lab.SCENARIOS:
        for i in range(archive['config']['repeats']):
            trial = lab.make_trial(archive['config']['seed'], 'test', scenario, i)
            results.append(lab.score(trial, lab.simulate(trial.inputs, 'adaptive', archive['estimates'])))
    assert sum(r['recommendation'] == 'full' for r in results) == 150
    assert lab.metrics(results)['successes'] == 270
    assert lab.metrics(results)['total_cost'] == 990


@pytest.mark.parametrize('changes', [dict(repeats=0), dict(repeats=201), dict(maximum_residual_risk=1),
                                     dict(loss_per_error=float('nan')), dict(minimum_cases=0)])
def test_invalid_config(changes):
    with pytest.raises(ValueError):
        lab.Config(**changes)
