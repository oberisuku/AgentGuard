"""D09 paired transfer experiment. Switches are confined to the offline runner."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
from random import Random
from statistics import median

from app import dependencies as dag, live_recheck as live, recheck, repair
from app.drift import DriftGuard
from . import recheck as lab


BUDGETS = (0, 4, 8, 12, 16)
ARMS = ('full', 'no_feedback', 'no_impact', 'no_drift', 'no_reuse', 'no_repair')
# Each row specifies the four local fields and how the first three roll up.
WORKLOADS = {
    'inventory': (('sum_product', 'sum', 'max', 'median'), (sum, sum, max)),
    'latency': (('max', 'min', 'count', 'median'), (max, min, sum)),
    'energy': (('sum', 'max', 'min', 'median'), (sum, max, min)),
}


def layout(name):
    fields, reductions = WORKLOADS[name]
    graph, targets, rollups = [], [], {}
    kind = 'csv' if name == 'inventory' else 'json'
    for b in lab.BATCHES:
        for col in (('price', 'units') if kind == 'csv' else ('samples',)):
            graph.append(dag.DependencyNode(id=b + '.' + col, kind=kind, evidence_id=b,
                                            selector=col if kind == 'csv' else '/samples'))
        for op in fields:
            key = b + '.' + op
            cols = ['samples']
            if kind == 'csv':
                cols = ['price', 'units'] if op == 'sum_product' else ['units' if op == 'sum' else 'price']
            graph.append(dag.DependencyNode(id=key, kind=op, depends_on=[b + '.' + c for c in cols]))
            targets.append(live.Target(node_id=key, artifact_id='report', pointer='/' + key))
    for i, (op, reduce) in enumerate(zip(fields, reductions)):
        keys = [b + '.' + op for b in lab.BATCHES]
        if i == 0:
            rollups['west'] = (reduce, keys[:2])
            rollups['east'] = (reduce, keys[2:])
            keys = ['west', 'east']
        rollups[op] = (reduce, keys)
    for key, (_, parents) in rollups.items():
        graph.append(dag.DependencyNode(id=key, kind='bundle', depends_on=parents))
    config = live.LiveRecheck(targets=targets, budget=len(targets))
    config.validate_graph(graph)
    nodes, sources, impact = live.prepare(graph, config)
    return graph, nodes, sources, impact, rollups


def sample(name, scope, scenario):
    """Labels come from the generator, independently of both Hub implementations."""
    rng = Random(scope)
    converted = rng.sample(lab.BATCHES, 2)
    channels = {b: 'converted' if b in converted else 'standard' for b in lab.BATCHES}
    files, truth = {}, {}
    for b in lab.BATCHES:
        length = rng.randint(5, 20)
        if name == 'inventory':
            price = [rng.randint(50, 5000) for _ in range(length)]
            units = [rng.randint(1, 120) for _ in price]
            files[b] = ('price,units\n' + ''.join(f'{p},{u}\n' for p, u in zip(price, units))).encode()
            values = (sum(p * u for p, u in zip(price, units)), sum(units), max(price), median(price))
        else:
            samples = [rng.randint(1, 3000) if name == 'latency' else rng.randint(-300, 900)
                       for _ in range(length)]
            files[b] = json.dumps(dict(samples=samples)).encode()
            values = ((max(samples), min(samples), length, median(samples)) if name == 'latency'
                      else (sum(samples), max(samples), min(samples), median(samples)))
        truth.update({b + '.' + op: v for op, v in zip(WORKLOADS[name][0], values)})
    # Reuse the D05 sampling process with new task IDs, operators and numerical ranges.
    aliases = dict(zip(lab.KEYS, truth))
    initial = truth.copy()
    for key in lab.perturbations(rng, scenario, channels):
        initial[aliases[key]] -= rng.randint(1, 4)
    damaged = rng.choice(list(truth)) if rng.randrange(2) else None
    return files, channels, json.dumps(initial).encode(), damaged, truth


def recover(graph, files, scope, damaged):
    inputs = {b: (dag.digest(raw), raw) for b, raw in files.items()}
    original, _ = dag.evaluate(graph, inputs)
    anchors = dag.pin(graph, original, scope)
    if damaged:
        prior = original[damaged]
        value = prior['value'] + 1 if type(prior['value']) is int else '1' + prior['value']
        prior.update(value=value, digest=dag.fingerprint(value))
    # These two deterministic results are shared across budgets, independent of the scheduler.
    selective = dag.evaluate(graph, inputs, original, anchors=anchors, scope=scope)
    fresh = dag.evaluate(graph, inputs)
    if selective[0] != fresh[0]:
        raise AssertionError('recovery differs from a fresh calculation')
    return selective, fresh


def replay(arm, nodes, sources, impact, guard, budget, files, raw, recovered, *, objectives=None):
    values, rows = recovered
    initial = json.loads(raw)
    edits = {}

    def verify(key):
        kind = key.split('.')[1]
        exact = live.replay(sources[key], kind, files)
        answer = str(values[key]['value'])
        if live._number(answer) != exact:
            raise AssertionError('independent result disagrees with Hub')
        if live._number(str(initial[key])) == exact:
            return False
        if arm != 'no_repair':
            edits['/' + key] = answer
        return True

    model = guard.pooled if guard.mode == 'pooled' else guard.historical
    weights = dict.fromkeys(impact, 1) if arm == 'no_impact' else impact
    strategy = 'frozen' if arm == 'no_feedback' else 'adaptive'
    trace = recheck.schedule(nodes, weights, model, budget, strategy, verify, seed='paired',
                             objectives=objectives)
    event = guard.observe(nodes, trace) if arm != 'no_drift' else None
    output = repair.patch_json(raw, edits) if edits else raw
    counts = dict(checks=len(trace), found=sum(s['mismatch'] for s in trace), edits=len(edits),
                  recomputed=sum(r['status'] == 'recomputed' and 'value' in r for r in rows),
                  switches=int(bool(event and event['mode'] != event['next_mode'])))
    return dict(trace=trace, transition=event, output=json.loads(output), counts=counts)


def deliver(values, rollups):
    cells = values.copy()
    for key, (reduce, parents) in rollups.items():
        cells[key] = reduce([cells[p] for p in parents])
    return cells


def score(result, expected, rollups):
    actual = deliver(result['output'], rollups)
    residual = [k for k, v in expected.items() if actual[k] != v]
    result['wrong'] = residual
    result['counts'].update(correct=int(not residual), wrong=len(residual),
                            propagated=sum(k in rollups for k in residual))


def run(seed=lab.SEED, phase_size=30, training=240, *, stream=None):
    if phase_size < 1 or training < 1:
        raise ValueError('positive phase and training sizes required')
    model = lab.calibrate(seed, training)
    summary = dict(protocol='d09-v1', synthetic=True, seed=seed, training=training, phase_size=phase_size,
                   evidence_ratio=100, budgets=list(BUDGETS), cases=3 * phase_size, workloads={})
    for name in WORKLOADS:
        graph, base, sources, impact, rollups = layout(name)
        totals = {str(b): {a: Counter() for a in ARMS} for b in BUDGETS}
        guards = {(b, a): DriftGuard(model, evidence_ratio=summary['evidence_ratio'])
                  for b in BUDGETS for a in ARMS}
        manifest = []
        for index in range(3 * phase_size):
            phase = index // phase_size
            scope = f'{seed}/d09/{name}/{index}'
            files, channels, raw, damaged, truth = sample(name, scope, 'shift' if phase == 1 else 'matched')
            digest = dag.fingerprint([scope, [dag.digest(v) for v in files.values()], channels,
                                      dag.digest(raw), damaged])
            manifest.append(digest)
            nodes = [replace(n, channel=channels[n.batch]) for n in base]
            selective, fresh = recover(graph, files, scope, damaged)
            expected = deliver(truth, rollups)
            errors = sum(v != truth[k] for k, v in json.loads(raw).items())
            for budget in BUDGETS:
                results = {}
                for arm in ARMS:
                    recovered = fresh if arm == 'no_reuse' else selective
                    results[arm] = replay(arm, nodes, sources, impact, guards[budget, arm], budget,
                                          files, raw, recovered)
                for result in results.values():
                    score(result, expected, rollups)
                ref = results['full']['counts']['wrong']
                for arm, result in results.items():
                    n = result['counts']
                    n.update(errors=errors, wins=int(ref < n['wrong']), losses=int(ref > n['wrong']))
                    totals[str(budget)][arm].update(n)
                if stream is not None:
                    line = dict(scope=scope, digest=digest, phase=phase, budget=budget, damaged=damaged,
                                channels=channels, initial=json.loads(raw), expected=expected, arms=results)
                    stream.write(json.dumps(line, separators=(',', ':'), allow_nan=False) + '\n')
        summary['workloads'][name] = dict(manifest=dag.fingerprint(manifest), metrics=totals)
    return summary


def web_module(summary):
    return ('// Generated by experiments.ablation from paired synthetic tasks.\n'
            'export const ablationResults = ' + json.dumps(summary, separators=(',', ':')) + ';\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--web', action='store_true')
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        with (args.out / 'trials.jsonl').open('w', encoding='utf8') as file:
            summary = run(stream=file)
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    else:
        summary = run()
    if args.web:
        (Path(__file__).resolve().parents[1] / 'web/ablation_results.js').write_text(
            web_module(summary), encoding='utf8')
    for name, workload in summary['workloads'].items():
        print(name, 'budget 8', {k: (v['correct'], v['wrong'], v['propagated'])
                                for k, v in workload['metrics']['8'].items()})


if __name__ == '__main__':
    main()
