"""D09 exact arithmetic, bounded recovery and reproducible paired experiments."""
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import dependencies as dag, live_recheck as live
from experiments import ablation as experiment


def product_graph():
    return [dag.DependencyNode(id=k, kind='json', selector='/' + k, evidence_id='src') for k in ('p', 'q')] + [
        dag.DependencyNode(id='total', kind='sum_product', depends_on=['p', 'q']),
        dag.DependencyNode(id='peak', kind='max', depends_on=['p'])]


@pytest.mark.parametrize('invalid', ['missing', 'duplicate', 'cross', 'mixed', 'extra', 'derived'])
def test_validate_columns(invalid):
    graph = product_graph()
    req = [SimpleNamespace(source='file', id='src', input_id='base', include_text=True)]
    dag.validate_graph(graph, req)
    if invalid == 'missing':
        graph[2].depends_on.pop()
    elif invalid == 'duplicate':
        graph[1].selector = '/p'
    elif invalid == 'cross':
        graph[1].evidence_id = 'other'
        req.append(SimpleNamespace(source='file', id='other', input_id='second', include_text=True))
    elif invalid == 'mixed':
        graph[1].kind = 'csv'
    elif invalid == 'extra':
        graph[3].depends_on.append('q')
    else:
        graph[2].depends_on[1] = 'peak'
    with pytest.raises(ValueError):
        dag.validate_graph(graph, req)


@pytest.mark.parametrize('data', [b'{"p":[1],"q":[]}', b'{"p":[],"q":[]}', b'{"p":[false],"q":[1]}',
                                  b'{"p":[-1],"q":[null]}', b'{"p":[1],"q":1}'])
def test_malformed_pairs_block(data):
    graph = product_graph()
    result, rows = dag.evaluate(graph, {'src': (dag.digest(data), data)})
    assert 'total' not in result and next(r for r in rows if r['id'] == 'total')['status'] == 'blocked'
    with pytest.raises(ValueError):
        live.replay(graph[:2], 'sum_product', {'src': data})


def test_exact_arithmetic_and_two_parent_invalidation():
    graph = product_graph()
    big = '9' * 32 + '.' + '9' * 32
    assert live._number(dag.aggregate('sum_product', [big, big], [big, big])) == 2 * Fraction(big) ** 2
    raw = b'{"p":[3.14,-4.5,2,1.01],"q":[6,2,3,0]}'
    for kind, want in [('median', Fraction(301, 200)), ('min', Fraction(-9, 2)), ('max', Fraction(157, 50))]:
        assert live.independent(graph[0], kind, raw) == want
        assert live._number(dag.aggregate(kind, dag.parse('json', raw)['p'])) == want
        with pytest.raises(ValueError):
            dag.aggregate(kind, [])
    base, _ = dag.evaluate(graph, {'src': (dag.digest(raw), raw)})
    assert live.replay(graph[:2], 'sum_product', {'src': raw}) == Fraction(396, 25)
    assert base['total']['value'] == '15.84'
    anchors = dag.pin(graph, base, 'scope')
    changed = raw.replace(b'6,2', b'6,3')
    now, rows = dag.evaluate(graph, {'src': (dag.digest(changed), changed)}, base, anchors=anchors, scope='scope')
    assert now['total']['value'] == '11.34'
    assert {r['id']: r['status'] for r in rows if 'value' in r} == {'total': 'recomputed', 'peak': 'reused'}


def test_paired_traces_and_repair_boundaries():
    stream = StringIO()
    experiment.run(19, 2, 10, stream=stream)
    ids = {}
    for row in map(json.loads, stream.getvalue().splitlines()):
        assert ids.setdefault(row['scope'], row['digest']) == row['digest']
        arms = row['arms']
        assert arms['full']['trace'] == arms['no_repair']['trace'] == arms['no_reuse']['trace']
        assert arms['full']['output'] == arms['no_reuse']['output']
        assert arms['no_repair']['output'] == row['initial']
        assert arms['no_drift']['transition'] is None
        assert arms['full']['counts']['recomputed'] == int(bool(row['damaged']))
        for name, result in arms.items():
            selected = {s['node'] for s in result['trace']}
            assert len(selected) == len(result['trace']) == row['budget']
            for key, before in row['initial'].items():
                expected = row['expected'][key] if key in selected and name != 'no_repair' else before
                assert result['output'][key] == expected
            if name == 'no_impact':
                assert all(s['impact'] == 1 for s in result['trace'])
            if name == 'no_feedback':
                assert all(s['risk_after'] in (None, s['risk_before']) for s in result['trace'])
    assert len(ids) == 18


def test_published_ablation_is_reproducible():
    summary = experiment.run()
    web = Path(__file__).resolve().parents[1] / 'web/ablation_results.js'
    assert web.read_text(encoding='utf8') == experiment.web_module(summary)
    for workload in summary['workloads'].values():
        for b, arms in workload['metrics'].items():
            assert len({row['errors'] for row in arms.values()}) == 1
            assert arms['no_reuse']['recomputed'] == 16 * summary['cases']
            assert arms['no_reuse']['wins'] == arms['no_reuse']['losses'] == 0
            for name, row in arms.items():
                assert row['checks'] == int(b) * summary['cases']
                assert row['wrong'] == row['errors'] - row['edits'] + row['propagated']
                if b == '0':
                    assert not row['edits'] and not row['switches']
                if b == '16' and name != 'no_repair':
                    assert row['correct'] == summary['cases'] and not row['wrong']
