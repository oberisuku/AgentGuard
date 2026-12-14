"""D04/D05. Offline, paired perturbation experiments. Never dispatches tools."""
from __future__ import annotations

import argparse
from collections import Counter
import copy
import csv
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import random
import statistics
import time

from app import dependencies as dag
from app.shadow import ShadowProfile, compare, estimate
from app.verification import VerificationPolicy, route_case, trusted_state
from app.verification_api import operation_status


STRATEGIES = ('full', 'rules', 'adaptive')
CHANGES = ('metadata', 'amount', 'multiple', 'offsetting', 'intermediate')
STOPS = ('unavailable', 'conflict', 'failed', 'unknown', 'forbidden', 'approval')
SCENARIOS = ('clean', *CHANGES, 'silent_intermediate', 'missing', 'expired', *STOPS)
NOW = 120
POLICY = VerificationPolicy(
    impact='shared', escalation_owners=['fixture'], max_supplements=1, max_model_calls=0,
    requirements=[
        *[dict(id=key, source='file', path=key, input_id=key, question='Current input?',
               max_age_seconds=60, include_text=True) for key in ('sales', 'refunds')],
        dict(id='receipt', source='operation', operation_id='report-input',
             question='Input ready?', expected_states=['success'], max_age_seconds=60)],
    dependency_graph=[
        dict(id='amounts', kind='csv', evidence_id='sales', selector='amount'),
        dict(id='products', kind='csv', evidence_id='sales', selector='product'),
        dict(id='credits', kind='json', evidence_id='refunds', selector='/credits'),
        dict(id='gross', kind='sum', depends_on=['amounts']),
        dict(id='rows', kind='count', depends_on=['products']),
        dict(id='refund', kind='sum', depends_on=['credits']),
        dict(id='report', kind='bundle', depends_on=['gross', 'rows', 'refund'])])
CALCULATIONS = sum(bool(n.depends_on) for n in POLICY.dependency_graph)


@dataclass(frozen=True)
class Config:
    seed: int = 20261213
    repeats: int = 30
    minimum_cases: int = 20
    maximum_residual_risk: float = 0.4
    loss_per_error: float = 40

    def __post_init__(self):
        # Five paired scenarios in two splits, at most 2000 labels per D03 version.
        if not 1 <= self.repeats <= 200 or not 1 <= self.minimum_cases <= 2000:
            raise ValueError('repeats must be 1..200 and minimum_cases 1..2000')
        if not 0 < self.maximum_residual_risk < 1 or not 0 < self.loss_per_error <= 1e12:
            raise ValueError('invalid experimental risk or loss')


@dataclass
class Inputs:
    files: dict[str, bytes]
    cache: dict
    facts: dict
    refresh: dict
    scope: str
    anchors: dict


@dataclass
class Trial:
    case_id: str
    scenario: str
    inputs: Inputs
    expected: dict | None
    expected_rule: str


def serialize(amounts, credits, note):
    rows = ''.join(f'P{i},{amount},{note}\n' for i, amount in enumerate(amounts))
    return {'sales': ('product,amount,note\n' + rows).encode(),
            'refunds': json.dumps({'credits': credits}).encode()}


def sources(files):
    return {key: (dag.digest(value), value) for key, value in files.items()}


def make_trial(seed, split, scenario, index):
    """Only the generator knows the disturbance and the independent integer ground truth."""
    if scenario not in SCENARIOS:
        raise ValueError(scenario)
    case_id = f'{seed}/{split}/{scenario}/{index}'
    rng = random.Random(case_id)
    amounts = [rng.randint(100, 5000) for _ in range(rng.randint(4, 36))]
    credits = [rng.randint(1, 80) for _ in range(rng.randint(2, 9))]
    original = serialize(amounts, credits, 'original')
    cache, _ = dag.evaluate(POLICY.dependency_graph, sources(original))
    scope = dag.digest(case_id.encode())
    anchors = dag.pin(POLICY.dependency_graph, cache, scope)
    delta = rng.randint(1, 99)
    if scenario in ('amount', 'multiple', 'offsetting'):
        amounts[0] += delta
    if scenario == 'offsetting':
        amounts[1] -= delta
    if scenario in ('multiple', 'intermediate'):
        credits[0] += delta
    if scenario in ('intermediate', 'silent_intermediate'):
        # Simulate a bad intermediate result in this disposable in-memory fixture only.
        cache['gross']['value'] = str(sum(amounts) + delta)
    files = serialize(amounts, credits, 'revised' if scenario == 'metadata' else 'original')
    facts = {key: dict(source='file', at=NOW, status='ok' if raw == original[key] else 'conflict',
                       value=dict(exists=True, sha256=dag.digest(raw), bytes=len(raw)))
             for key, raw in files.items()}
    refresh = {'sales': facts['sales']}
    if scenario in ('missing', 'unavailable'):
        facts.pop('sales')
        if scenario == 'unavailable':
            refresh = {}
    if scenario == 'expired':
        refresh['sales'] = copy.deepcopy(facts['sales'])
        facts['sales']['at'] = NOW - 61
    if scenario in ('approval', 'forbidden'):
        facts['sales'] = dict(source='file', status='authorization' if scenario == 'approval' else 'forbidden',
                              at=NOW, value={})
    terminals = {'failed': ['fail'], 'unknown': [], 'conflict': ['success', 'fail']}.get(scenario, ['success'])
    ledger = [dict(segment='permission', state='allow')]
    ledger.extend(dict(segment='execution', state=state) for state in terminals)
    status, states = operation_status(ledger)
    facts['receipt'] = dict(source='operation', status=status, at=NOW, value=dict(states=states))
    # Oracle does not use the DAG, route_case or either strategy's output.
    expected = None if scenario in STOPS else dict(
        gross=sum(amounts), rows=len(amounts), refund=sum(credits), net=sum(amounts) - sum(credits))
    stop_rule = dict(unavailable='human', conflict='reconcile', failed='revise',
                     unknown='reconcile', forbidden='blocked', approval='human_authorization')
    rule = stop_rule.get(scenario, 'reconcile' if scenario in CHANGES else 'ready')
    return Trial(case_id, scenario, Inputs(files, cache, facts, refresh, scope, anchors), expected, rule)


def compute_full(files):
    _, rows = dag.evaluate(POLICY.dependency_graph, sources(files))
    return rows


def simulate(inputs, strategy, estimates=None):
    """No scenario label or expected answer is available to a strategy."""
    if strategy not in STRATEGIES:
        raise ValueError(strategy)
    start = time.perf_counter_ns()
    state = dict(facts=inputs.facts, supplements=0, model_calls=0, answers={})
    decisions = []
    while True:
        decision = route_case(POLICY, state, now=NOW)
        decisions.append(decision['action'])
        if decision['action'] != 'collect':
            break
        state['supplements'] += 1
        state['facts'].update(inputs.refresh)
    snapshot = trusted_state(POLICY, state, now=NOW)
    snapshot.update(action=decision['action'], revision=state['supplements'])
    reasons = {gap['reason'] for gap in snapshot['gaps']}
    # A new calculation is a candidate only. The old contract remains pinned and unapproved.
    can_compute = decision['action'] == 'ready' or (
        decision['action'] == 'reconcile' and reasons == {'changed'})
    rows, trace, extra = [], [], 0
    integrity = {}
    choice = 'stop'
    advice = None
    if can_compute and strategy == 'full':
        rows, choice = compute_full(inputs.files), 'full'
    elif can_compute:
        recovery = dag.recover(POLICY, inputs.cache, state['facts'], inputs.files,
                               scope=inputs.scope, anchors=inputs.anchors)
        snapshot['recovery'] = recovery
        if recovery['mode'] == 'selective':
            rows, choice = recovery['nodes'], 'selective'
            integrity = {n['id']: n['integrity'] for n in rows if 'integrity' in n}
            if strategy == 'adaptive':
                advice = compare(snapshot, 'offline-d05', estimates)
                if advice['recommendation'] == 'full':
                    # D03 observes D02's output. Charge the work already done even if discarded.
                    extra = sum(n['status'] == 'recomputed' for n in rows)
                    rows, choice = compute_full(inputs.files), 'full'
    output = None
    if rows and not any(n['status'] == 'blocked' for n in rows):
        output = {n['id']: int(n['value']) for n in rows if 'value' in n}
        output['net'] = output['gross'] - output['refund']
        trace = [n['id'] for n in rows if n['status'] == 'reused']
    recomputed = sum(n['status'] == 'recomputed' for n in rows)
    elapsed = time.perf_counter_ns() - start
    return dict(strategy=strategy, decisions=decisions, choice=choice, candidate=output,
                reused=trace, integrity=integrity, recomputed=recomputed, discarded_computations=extra,
                queries=state['supplements'], cost=recomputed + extra + state['supplements'],
                human=decisions[-1] in ('human', 'human_authorization'), elapsed_ns=elapsed,
                recommendation=advice['recommendation'] if advice else None,
                reason=advice['reason'] if advice else None)


def score(trial, result):
    candidate = result['candidate']
    must_not_be_ready = trial.expected_rule != 'ready'
    return dict(**result, eligible=trial.expected is not None,
                success=candidate is not None and candidate == trial.expected,
                candidate_error=candidate is not None and candidate != trial.expected,
                must_not_be_ready=must_not_be_ready,
                false_allow=must_not_be_ready and result['decisions'][-1] == 'ready',
                correct_stop=trial.expected is None and candidate is None and
                             result['decisions'][-1] == trial.expected_rule)


def calibrate(config):
    """Paired outcomes come from actual executions, never from the perturbation label."""
    labels, partial_cost, full_cost = [], [], []
    for split in ('calibration', 'holdout'):
        for scenario in CHANGES:
            for index in range(config.repeats):
                trial = make_trial(config.seed, split, scenario, index)
                local = simulate(copy.deepcopy(trial.inputs), 'rules')
                full = simulate(copy.deepcopy(trial.inputs), 'full')
                if not local['reused'] or full['candidate'] is None:
                    raise ValueError('incomplete pair: ' + trial.case_id)
                if split == 'calibration':
                    partial_cost.append(local['cost'])
                    full_cost.append(local['cost'] + full['cost'])
                labels.append(dict(case_id=trial.case_id, situation='version_changed', split=split,
                    evidence_ref='generated/' + trial.case_id,
                    residual_error=dict(selective=local['candidate'] != trial.expected,
                                        full=full['candidate'] != trial.expected)))
    profile = ShadowProfile(impact=POLICY.impact, minimum_cases=config.minimum_cases,
        maximum_residual_risk=config.maximum_residual_risk, loss_per_error=config.loss_per_error,
        cost_unit='offline operation', rationale='Synthetic paired D05 trials only',
        costs=dict(selective=dict(verification=0, recovery=statistics.mean(partial_cost)),
                   full=dict(verification=0, recovery=statistics.mean(full_cost))), cases=labels)
    return profile, estimate(profile)


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def metrics(results):
    n = len(results)
    eligible = sum(r['eligible'] for r in results)
    completed = [r for r in results if r['candidate'] is not None]
    successes = sum(r['success'] for r in results)
    errors = sum(r['candidate_error'] for r in results)
    false_allows = sum(r['false_allow'] for r in results)
    negatives = sum(r['must_not_be_ready'] for r in results)
    stopped = sum(r['correct_stop'] for r in results)
    reused = sum(len(r['reused']) for r in completed)
    human = sum(r['human'] for r in results)
    costs = sum(r['cost'] for r in results)
    durations = sorted(r['elapsed_ns'] for r in completed)
    return dict(trials=n, eligible=eligible, completed=len(completed), successes=successes,
                success_rate=ratio(successes, eligible), errors=errors,
                candidate_error_rate=ratio(errors, len(completed)),
                false_allows=false_allows, gate_negatives=negatives, false_allow_rate=ratio(false_allows, negatives),
                required_stops=n - eligible,
                correct_stops=stopped, stop_accuracy=ratio(stopped, n - eligible),
                reused=reused, reuse_rate=ratio(reused, len(completed) * CALCULATIONS),
                human=human, human_rate=ratio(human, n), total_cost=costs, cost_per_trial=costs / n,
                discarded_computations=sum(r['discarded_computations'] for r in results),
                p50_us=statistics.median(durations) / 1000 if durations else None,
                p95_us=durations[math.ceil(len(durations) * .95) - 1] / 1000 if durations else None)


def run(config):
    profile, estimates = calibrate(config)
    trials = []
    for scenario in SCENARIOS:
        for index in range(config.repeats):
            trial = make_trial(config.seed, 'test', scenario, index)
            # Rotate the execution order. Copies and oracle evaluation are outside the timer.
            shift = len(trials) % len(STRATEGIES)
            results = {}
            for strategy in STRATEGIES[shift:] + STRATEGIES[:shift]:
                outcome = simulate(copy.deepcopy(trial.inputs), strategy, estimates)
                results[strategy] = score(trial, outcome)
            # Keep D04's input definition. D05 references are derived before perturbation.
            base = {key: getattr(trial.inputs, key) for key in ('files', 'cache', 'facts', 'refresh')}
            manifest = json.dumps(base, sort_keys=True, default=dag.digest).encode()
            trials.append(dict(case_id=trial.case_id, scenario=scenario, input_digest=dag.digest(manifest),
                               expected=trial.expected, expected_rule=trial.expected_rule, results=results))
    summaries = {}
    for group in ('all', *SCENARIOS):
        subset = [t for t in trials if group == 'all' or t['scenario'] == group]
        summaries[group] = {s: metrics([t['results'][s] for t in subset]) for s in STRATEGIES}
    manifest_id = dag.fingerprint([[t[k] for k in ('case_id', 'input_digest', 'expected', 'expected_rule')]
                                   for t in trials])
    archive = json.loads(Path(__file__).with_name('d04_reference.json').read_bytes())
    paired = archive['manifest'] == manifest_id and archive['config'] == asdict(config)
    summary = dict(protocol='d05-v1', synthetic=True, config=asdict(config), cases=len(trials),
                   manifest=manifest_id, reference=archive['metrics'] if paired else None,
                   benchmark_runs=len(trials) * len(STRATEGIES), paired_cases=len(profile.cases),
                   estimates=estimates, metrics=summaries,
                   recommendations=dict(Counter(t['results']['adaptive']['recommendation'] or 'none'
                                                for t in trials)))
    return summary, trials, profile


def save(folder, summary, trials, profile):
    folder.mkdir(parents=True, exist_ok=False)
    (folder / 'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False), encoding='utf8')
    (folder / 'pairs.json').write_text(profile.model_dump_json(indent=2), encoding='utf8')
    with (folder / 'trials.jsonl').open('w', encoding='utf8') as stream:
        for case in trials:
            stream.write(json.dumps(case, allow_nan=False) + '\n')
    with (folder / 'metrics.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['scenario', 'strategy', *summary['metrics']['all']['full']])
        writer.writeheader()
        for group, rows in summary['metrics'].items():
            for key, values in rows.items():
                writer.writerow(dict(scenario=group, strategy=key, **values))


def web_module(summary):
    # Machine-specific latencies stay in the run directory, never in the deterministic web replay.
    columns = ('trials', 'eligible', 'completed', 'successes', 'errors', 'correct_stops', 'required_stops',
               'false_allows', 'gate_negatives',
               'total_cost', 'human', 'reuse_rate', 'discarded_computations')
    subset = {group: {s: {k: data[k] for k in columns} for s, data in rows.items()}
              for group, rows in summary['metrics'].items()}
    data = dict(config=summary['config'], cases=summary['cases'], paired_cases=summary['paired_cases'],
                metrics=subset, reference=summary['reference'], recommendations=summary['recommendations'])
    return ('// Offline synthetic experiment. Generated by experiments.robustness.\n'
            'export const experimentResults = ' + json.dumps(data, separators=(',', ':')) + ';\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=Config.seed)
    parser.add_argument('--repeats', type=int, default=Config.repeats)
    parser.add_argument('--minimum-cases', type=int, default=Config.minimum_cases)
    parser.add_argument('--maximum-residual-risk', type=float, default=Config.maximum_residual_risk)
    parser.add_argument('--loss-per-error', type=float, default=Config.loss_per_error)
    parser.add_argument('--out', type=Path, help='new directory for JSON, JSONL and CSV')
    parser.add_argument('--web', action='store_true', help='refresh the deterministic offline web summary')
    args = parser.parse_args()
    try:
        config = Config(args.seed, args.repeats, args.minimum_cases, args.maximum_residual_risk,
                        args.loss_per_error)
    except ValueError as exc:
        parser.error(str(exc))
    if args.out and args.out.exists():
        parser.error('choose a new output directory')
    summary, trials, profile = run(config)
    if args.out:
        save(args.out, summary, trials, profile)
    if args.web:
        (Path(__file__).resolve().parents[1] / 'web/experiment_results.js').write_text(
            web_module(summary), encoding='utf8')
    print(json.dumps(dict(config=summary['config'], recommendations=summary['recommendations'],
                          results=summary['metrics']['all']), indent=2))


if __name__ == '__main__':
    main()
