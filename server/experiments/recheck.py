"""D05-B: paired offline budget sweeps for initially wrong, internally consistent sums."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
from random import Random

from app import dependencies as dag
from app import recheck as plan


SEED = 20261214
BATCHES = ('A', 'B', 'C', 'D')
COLUMNS = ('material', 'labor', 'freight', 'service')
SCENARIOS = ('matched', 'isolated', 'cluster', 'shift', 'clean')
BUDGETS = (0, 2, 4, 8, 12, 16, 24, 48)
BLOCK = 8
KEYS = tuple(f'{b}.{col}' for b in BATCHES for col in COLUMNS)
GRAPH = [n for key in KEYS for n in (
    dag.DependencyNode(id='source.' + key, kind='json', evidence_id=key[0], selector='/' + key.split('.')[1]),
    dag.DependencyNode(id=key, kind='sum', depends_on=['source.' + key]))]
# Four branch totals, two category totals, procurement and total expenses.
REPORT = {
    **{b: [f'{b}.{col}' for col in COLUMNS] for b in BATCHES},
    'material': [b + '.material' for b in BATCHES],
    'labor': [b + '.labor' for b in BATCHES],
    'procurement': ['material', *[b + '.freight' for b in BATCHES]],
    'total': list(BATCHES),
}
IMPACT = plan.impacts(KEYS, REPORT)


@dataclass
class Case:
    nodes: list[plan.Node]
    files: dict[str, bytes]
    initial: dict[str, int]
    expected: dict[str, int]


def perturbations(rng, scenario, channels):
    if scenario == 'clean':
        return []
    if scenario == 'isolated':
        return [rng.choice(KEYS)]
    if scenario == 'cluster':
        batch = rng.choice(BATCHES)
        return [batch + '.' + col for col in rng.sample(COLUMNS, 3)]
    if scenario not in ('matched', 'shift'):
        raise ValueError('unknown scenario')
    errors = []
    for batch, channel in channels.items():
        # Synthetic sampling distributions only. The scheduler does not see these constants.
        heavy = (channel == 'converted') != (scenario == 'shift')
        draw = rng.randrange(100)
        count = rng.randint(2, 4) if draw < (40 if heavy else 6) else 1 if draw < (55 if heavy else 20) else 0
        errors.extend(batch + '.' + col for col in rng.sample(COLUMNS, count))
    return errors


def make_case(seed, split, scenario, index):
    scope = f'{seed}/{split}/{scenario}/{index}'
    rng = Random(scope)
    converted = rng.sample(BATCHES, 2)
    channels = {b: 'converted' if b in converted else 'standard' for b in BATCHES}
    nodes, files, truth = [], {}, {}
    for b in BATCHES:
        columns = {}
        for col in COLUMNS:
            key = b + '.' + col
            cost = rng.randint(1, 3)
            nodes.append(plan.Node(key, b, channels[b], cost))
            items = [rng.randint(10, 500) for _ in range(BLOCK * cost)]
            columns[col] = items
            truth[key] = sum(items)
        files[b] = json.dumps(columns).encode()
    sources = {b: (dag.digest(raw), raw) for b, raw in files.items()}
    cache, _ = dag.evaluate(GRAPH, sources)
    # Model omitted expenses BEFORE the creation record is produced. Never change the inputs.
    for key in perturbations(rng, scenario, channels):
        value = str(int(cache[key]['value']) - rng.randint(1, 9))
        cache[key].update(value=value, digest=dag.fingerprint(value))
    anchors = dag.pin(GRAPH, cache, scope)
    results, rows = dag.evaluate(GRAPH, sources, cache, anchors=anchors, scope=scope)
    if sum(row.get('integrity') == 'verified' for row in rows) != len(nodes):
        raise ValueError('inconsistent fixture')
    return Case(nodes, files, {key: int(results[key]['value']) for key in KEYS}, truth)


def independent_sum(files, key):
    """Read the original integer column directly, without DAG projections, cached sums or labels."""
    batch, column = key.split('.')
    items = json.loads(files[batch])[column]
    if not isinstance(items, list) or not all(type(n) is int for n in items):
        raise ValueError('expected integer expenses')
    return sum(items)


def calibrate(seed, count):
    samples = []
    for i in range(count):
        case = make_case(seed, 'calibration', 'matched', i)
        for batch in BATCHES:
            nodes = [n for n in case.nodes if n.batch == batch]
            errors = sum(case.initial[n.key] != independent_sum(case.files, n.key) for n in nodes)
            samples.append((nodes[0].channel, len(nodes), errors))
    return plan.fit(samples)


def deliver(values):
    cells = {}
    for key, parents in REPORT.items():
        cells[key] = sum(values[p] if p in values else cells[p] for p in parents)
    return cells


def oracle(values):
    # Independent layout, deliberately not built from REPORT.
    return {**{b: sum(v for k, v in values.items() if k.startswith(b + '.')) for b in BATCHES},
            'material': sum(v for k, v in values.items() if k.endswith('.material')),
            'labor': sum(v for k, v in values.items() if k.endswith('.labor')),
            'procurement': sum(v for k, v in values.items() if k.endswith(('.material', '.freight'))),
            'total': sum(values.values())}


def replay(nodes, files, initial, model, strategy, budget, seed):
    values = initial.copy()

    def verify(key):
        result = independent_sum(files, key)
        changed = result != values[key]
        values[key] = result
        return changed

    trace = plan.schedule(nodes, IMPACT, model, budget, strategy, verify, seed=seed)
    return trace, deliver(values)


def score(case, trace, output):
    expected = oracle(case.expected)
    wrong = {key for key in KEYS if case.initial[key] != case.expected[key]}
    found = {step['node'] for step in trace if step['mismatch']}
    residual = sum(output[key] != value for key, value in expected.items())
    return dict(cases=1, errors=len(wrong), detected=len(wrong & found), false_positives=len(found - wrong),
                affected=int(bool(wrong)), propagated=int(residual > 0), wrong_cells=residual,
                cells=len(expected), checks=len(trace), spent=sum(step['cost'] for step in trace))


def metrics(totals):
    def ratio(x, y):
        return x / y if y else None
    return dict(**totals, detection=ratio(totals['detected'], totals['errors']),
                propagation=ratio(totals['propagated'], totals['affected']),
                cell_error=ratio(totals['wrong_cells'], totals['cells']),
                mean_cost=ratio(totals['spent'], totals['cases']))


def run(seed=SEED, repeats=60, training=240, *, stream=None):
    if not 1 <= repeats <= 500 or not 1 <= training <= 2000:
        raise ValueError('use 1..500 test repeats and 1..2000 calibration tasks')
    model = calibrate(seed, training)
    groups = ('all', *SCENARIOS)
    totals = {group: {str(b): {s: Counter() for s in plan.STRATEGIES} for b in BUDGETS} for group in groups}
    examples, manifests = {}, []
    for scenario in SCENARIOS:
        for i in range(repeats):
            case_id = f'{seed}/test/{scenario}/{i}'
            case = make_case(seed, 'test', scenario, i)
            digest = dag.fingerprint([case_id, {b: dag.digest(f) for b, f in case.files.items()},
                                      [vars(n) for n in case.nodes], case.initial, case.expected])
            manifests.append(digest)
            if stream:
                record = dict(case_id=case_id, digest=digest, initial=case.initial, expected=case.expected,
                              nodes=[vars(n) for n in case.nodes], results={})
            for budget in BUDGETS:
                key = str(budget)
                if stream:
                    record['results'][key] = {}
                for strategy in plan.STRATEGIES:
                    trace, output = replay(case.nodes, case.files, case.initial, model, strategy, budget,
                                           f'{seed}/order/{len(manifests)}')
                    counts = score(case, trace, output)
                    for group in ('all', scenario):
                        totals[group][key][strategy].update(counts)
                    if stream:
                        record['results'][key][strategy] = dict(counts=counts, trace=trace, output=output)
                    if i == 0 and strategy == 'adaptive':
                        examples.setdefault(scenario, {})[key] = trace
            if stream:
                stream.write(json.dumps(record, separators=(',', ':')) + '\n')
    for group in totals.values():
        for arms in group.values():
            for strategy, counts in arms.items():
                arms[strategy] = metrics(counts)
    return dict(protocol='d05-b-v1', synthetic=True, seed=seed, repeats=repeats, training=training,
                model={channel: list(counts) for (channel, _), counts in model.items()}, budgets=list(BUDGETS),
                cases=len(manifests), manifest=dag.fingerprint(manifests), metrics=totals, examples=examples)


def web_module(summary):
    return ('// Generated by experiments.recheck from synthetic offline tasks.\n'
            'export const recheckResults = ' + json.dumps(summary, separators=(',', ':')) + ';\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--repeats', type=int, default=60)
    parser.add_argument('--training', type=int, default=240)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--web', action='store_true')
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        with (args.out / 'trials.jsonl').open('w', encoding='utf8') as stream:
            summary = run(args.seed, args.repeats, args.training, stream=stream)
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    else:
        summary = run(args.seed, args.repeats, args.training)
    if args.web:
        (Path(__file__).resolve().parents[1] / 'web/recheck_results.js').write_text(
            web_module(summary), encoding='utf8')
    for budget, arms in summary['metrics']['all'].items():
        print(budget, {s: (m['detected'], m['propagated'], m['spent']) for s, m in arms.items()})


if __name__ == '__main__':
    main()
