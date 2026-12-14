"""D06. Paired sequential replays using the original D05-B test inputs."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from app import dependencies as dag
from app.drift import DriftGuard
from experiments import recheck as lab


RATIOS = (10, 100, 1000)
PHASES = ('before', 'during', 'after')
ARMS = ('fixed', 'adaptive', 'pooled')
STREAMS = ('reversal', 'stable')


def fixture(seed, phase_size):
    """Stable control and reversal share identical initial and recovery tasks."""
    for position in range(phase_size * 3):
        phase = PHASES[position // phase_size]
        matched = lab.make_case(seed, 'test', 'matched', position)
        yield position + 1, phase, matched, ('stable',) if phase == 'during' else STREAMS
        if phase == 'during':
            shifted = lab.make_case(seed, 'test', 'shift', position - phase_size)
            yield position + 1, phase, shifted, ('reversal',)


def evaluate(case, historical, pooled, budget):
    """Only these three deterministic action sequences are needed for paired replay."""
    arms = {}
    for name in ARMS:
        model = pooled if name == 'pooled' else historical
        strategy = 'fixed' if name == 'fixed' else 'adaptive'
        trace, output = lab.replay(case.nodes, case.files, case.initial, model, strategy, budget, '')
        arms[name] = dict(trace=trace, counts=lab.score(case, trace, output))
    return arms


class Experiment:
    def __init__(self, model, ratio):
        self.guard = DriftGuard(model, evidence_ratio=ratio)
        self.stats = {phase: {arm: Counter() for arm in (*ARMS, 'guarded')} for phase in PHASES}
        self.events = []
        self.pooled_tasks = Counter()

    def advance(self, nodes, arms):
        # Mode is fixed by earlier tasks. Never use unselected observations for switching.
        chosen = arms[self.guard.mode]
        return self.guard.observe(nodes, chosen['trace'])

    def record(self, position, phase, arms, state):
        if state['mode'] != state['next_mode']:
            self.events.append(dict(task=position, **state))
        if state['mode'] == 'pooled':
            self.pooled_tasks[phase] += 1
        for arm in ARMS:
            self.stats[phase][arm].update(arms[arm]['counts'])
        self.stats[phase]['guarded'].update(arms[state['mode']]['counts'])

    def summary(self):
        metrics = {phase: {arm: lab.metrics(c) for arm, c in values.items()}
                   for phase, values in self.stats.items()}
        return dict(metrics=metrics, events=self.events,
                    pooled_tasks={phase: self.pooled_tasks[phase] for phase in PHASES})


def run(seed=lab.SEED, phase_size=60, training=240, *, stream=None):
    if not 1 <= phase_size <= 500 or not 1 <= training <= 2000:
        raise ValueError('use 1..500 tasks per phase and 1..2000 calibration tasks')
    model = lab.calibrate(seed, training)
    arms = {name: {str(budget): {str(r): Experiment(model, r) for r in RATIOS}
                   for budget in lab.BUDGETS} for name in STREAMS}
    manifest = {name: [] for name in STREAMS}
    for position, phase, case, streams in fixture(seed, phase_size):
        shifted = streams == ('reversal',)
        index = position - 1 - (phase_size if shifted else 0)
        case_id = f'{seed}/test/{"shift" if shifted else "matched"}/{index}'
        digest = dag.fingerprint([case_id, {b: dag.digest(f) for b, f in case.files.items()},
                                  [vars(n) for n in case.nodes], case.initial, case.expected])
        for name in streams:
            manifest[name].append(digest)
        for budget in lab.BUDGETS:
            variants = arms[streams[0]][str(budget)]
            results = evaluate(case, model, next(iter(variants.values())).guard.pooled, budget)
            decisions = {}
            for name in streams:
                decisions[name] = {}
                for ratio, trial in arms[name][str(budget)].items():
                    state = trial.advance(case.nodes, results)
                    trial.record(position, phase, results, state)
                    decisions[name][ratio] = state
            if stream is not None:
                line = dict(task=position, phase=phase, case_id=case_id, digest=digest,
                            budget=budget, arms=results, decisions=decisions)
                stream.write(json.dumps(line, separators=(',', ':'), allow_nan=False) + '\n')
    summaries = {name: {b: {r: trial.summary() for r, trial in variants.items()}
                        for b, variants in budgets.items()} for name, budgets in arms.items()}
    return dict(protocol='d06-v1', synthetic=True, seed=seed, phase_size=phase_size, training=training,
                ratios=list(RATIOS), budgets=list(lab.BUDGETS), streams=summaries,
                manifest={name: dag.fingerprint(ids) for name, ids in manifest.items()})


def compact(trial):
    metrics = {phase: {arm: [row['detected'], row['errors'], row['propagated'],
                             row['affected'], round(row['mean_cost'], 2)]
                       for arm, row in rows.items()} for phase, rows in trial['metrics'].items()}
    events = [[e['task'], e['next_mode'], round(e['accumulated'], 3)] for e in trial['events']]
    return dict(metrics=metrics, events=events, pooled=trial['pooled_tasks'])


def web_module(summary):
    """Compact phase metrics and actual transition evidence for the portal."""
    streams = {}
    for name, budgets in summary['streams'].items():
        streams[name] = {}
        for b, variants in budgets.items():
            streams[name][b] = {r: compact(trial) for r, trial in variants.items()}
    data = dict(size=summary['phase_size'], budgets=summary['budgets'], ratios=summary['ratios'], streams=streams)
    return ('// Generated by experiments.drift from paired synthetic task streams.\n'
            'export const driftResults = ' + json.dumps(data, separators=(',', ':')) + ';\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=lab.SEED)
    parser.add_argument('--phase-size', type=int, default=60)
    parser.add_argument('--training', type=int, default=240)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--web', action='store_true')
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        with (args.out / 'trials.jsonl').open('w', encoding='utf8') as file:
            summary = run(args.seed, args.phase_size, args.training, stream=file)
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    else:
        summary = run(args.seed, args.phase_size, args.training)
    if args.web:
        (Path(__file__).resolve().parents[1] / 'web/drift_results.js').write_text(
            web_module(summary), encoding='utf8')
    for name, budgets in summary['streams'].items():
        for ratio, trial in budgets['12'].items():
            print(name, ratio, 'switches', [e['task'] for e in trial['events']])
            for phase, rows in trial['metrics'].items():
                print(phase, {arm: (r['detected'], r['propagated']) for arm, r in rows.items()})


if __name__ == '__main__':
    main()
