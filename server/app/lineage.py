"""D11-B. Derive versioned dependencies inside a single member's planning store."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from graphlib import TopologicalSorter
import json
import re
import unicodedata

from .dependencies import fingerprint
from .permission_reviews import one


MAX_TASKS = 128
MAX_EDGES = 256


def capture(contract, verification):
    """Freeze a minimal projection at acceptance, never copy source bytes or paths."""
    if not verification or not contract.verification:
        return {}
    policy = contract.verification
    snapshot = verification['trusted_state']
    facts = verification['state']['facts']
    versions = {item.id: item.sha256 for item in contract.inputs}
    operations = set()
    for spec in policy.requirements:
        fact = facts.get(spec.id, {})
        if spec.source != 'operation' or fact.get('status') != 'ok':
            continue
        value = fact['value']
        events = value.get('evidence', [])
        permissions = [e for e in events if e['segment'] == 'permission']
        receipts = [e for e in events if e['segment'] == 'execution']
        if (value.get('states') == ['success'] and len(permissions) == len(receipts) == 1
                and permissions[0]['state'] == 'allow' and receipts[0]['state'] == 'success'
                and permissions[0]['event_id'] < receipts[0]['event_id']):
            operations.add((spec.session_id or verification['session_id'], permissions[0]['target']))
    files = {}
    for spec in policy.requirements:
        fact = facts.get(spec.id, {})
        if (spec.source == 'file' and spec.input_id and fact.get('status') == 'ok'
                and fact['value'].get('exists') and fact['value'].get('sha256') == versions[spec.input_id]):
            files[spec.id] = dict(input=spec.input_id, operation=(
                spec.session_id or verification['session_id'], spec.path) in operations)
    recovery = snapshot.get('recovery', {})
    observed = [n['id'] for n in recovery.get('nodes', []) if n['status'] != 'blocked'
                and recovery.get('mode') == 'selective']
    matched = [s['node'] for s in snapshot.get('recheck', {}).get('trace', []) if not s['mismatch']]
    return dict(files=files, observed=observed, matched=matched)


# Auditable, local domain vocabulary. These signals never give a scheduling vote.
CONCEPTS = {
    'sales': ('销售额', '销售合计', '营业收入', 'sales', 'revenue'),
    'inventory': ('库存', '存货', 'inventory', 'stock'),
    'quantity': ('产品条数', '产品数量', '商品数量', 'quantity', 'rows'),
    'latency': ('时延', '响应时间', '延迟', 'latency'),
    'energy': ('用电量', '电量', '能耗', 'energy'),
}


def concepts(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    words = set(re.findall('[a-z]+', text))
    return {name for name, terms in CONCEPTS.items()
            if any((term in words if term.isascii() else term in text) for term in terms)}


def overlaps(pointer, selector):
    # JSON Pointer paths are compared on complete, still-escaped tokens.
    return (selector == pointer or pointer.startswith(selector + '/') or selector.startswith(pointer + '/'))


def projections(contract, evidence, input_id, fields):
    """Map a producer's (pointer, root checks) to observed inputs and checked results."""
    policy = contract.get('verification') or {}
    files = {k: v for k, v in evidence.get('files', {}).items() if v['input'] == input_id}
    observed = set(evidence.get('observed', []))
    graph = policy.get('dependency_graph', [])
    related, used, selected = {}, set(), set()
    for node in graph:
        if node['id'] not in observed or node.get('evidence_id') not in files:
            continue
        keys = set()
        for pointer, checks in fields:
            if node['kind'] != 'json' or overlaps(pointer, node['selector']):
                keys.update(checks)
        if keys:
            selected.add(node['id'])
            related[node['id']] = keys
            used.update(keys)
    if not graph and files:
        used.update(*(checks for _, checks in fields))
    # Traverse calculations in dependency order, not declaration order.
    parents = {n['id']: n['depends_on'] for n in graph if n['id'] in observed and n['depends_on']}
    for key in TopologicalSorter(parents).static_order():
        if key in parents:
            related[key] = set().union(*(related.get(p, ()) for p in parents[key]))
    outputs = defaultdict(list)
    for target in (policy.get('recheck') or {}).get('targets', []):
        key = target['node_id']
        if key in evidence.get('matched', []) and related.get(key):
            outputs[target['artifact_id']].append((target['pointer'], related[key]))
    return used, sorted(selected), outputs, any(v['operation'] for v in files.values())


async def catalog(db, task):
    """Latest contract of each other task, with its latest accepted execution if available."""
    sql = """WITH latest AS (
        SELECT task_id, MAX(rowid) AS seq FROM planning_records
        WHERE kind='contract' AND task_id<>? GROUP BY task_id ORDER BY seq DESC LIMIT ?
    ), accepted AS (
        SELECT r.task_id, json_extract(r.document,'$.contract_id') AS cid, MAX(a.rowid) AS seq
        FROM planning_records a JOIN planning_records r
          ON r.id=json_extract(a.document,'$.run_id') AND r.task_id=a.task_id AND r.kind='run'
        WHERE a.kind='run_review' AND json_extract(a.document,'$.status')='accepted'
        GROUP BY r.task_id,cid
    )
    SELECT c.task_id, c.document AS policy, r.rowid AS seq,
           json_extract(r.document,'$.verification') AS result,
           json_extract(a.document,'$.lineage') AS evidence
    FROM latest l JOIN planning_records c ON c.rowid=l.seq
    LEFT JOIN accepted x ON x.cid=c.id AND x.task_id=c.task_id
    LEFT JOIN planning_records a ON a.rowid=x.seq
    LEFT JOIN planning_records r ON r.id=json_extract(a.document,'$.run_id') AND r.task_id=c.task_id
    ORDER BY r.rowid IS NULL,r.rowid,c.task_id"""
    async with db.execute(sql, (task, MAX_TASKS + 1)) as cursor:
        return [dict(task=r['task_id'], contract=json.loads(r['policy']), seq=r['seq'],
                     result=json.loads(r['result'] or '{}'), evidence=json.loads(r['evidence'] or '{}'))
                async for r in cursor]


def targets_of(contract):
    return ((contract.get('verification') or {}).get('recheck') or {}).get('targets', [])


async def discover(db, task, run_id):
    root = await one(db, """SELECT r.rowid AS seq,r.document,c.document AS policy
        FROM planning_records r JOIN planning_records c
          ON c.id=json_extract(r.document,'$.contract_id') AND r.task_id=c.task_id AND c.kind='contract'
        WHERE r.task_id=? AND r.kind='run' AND r.id=?""", (task, run_id))
    if not root:
        return None
    run = json.loads(root['document'])
    contract = json.loads(root['policy'])
    records = await catalog(db, task)
    if len(records) > MAX_TASKS:
        return dict(edges=[], truncated=True)
    outputs = []
    for artifact in contract['artifacts']:
        key = artifact['id']
        version = run['verification']['artifacts'].get(key, {}).get('sha256')
        if not version:
            continue
        # A repeat submission of the exact same version may use earlier observations.
        first = await one(db, """SELECT MIN(r.rowid) AS seq FROM planning_records r,
            json_each(r.document,'$.verification.artifacts') a WHERE r.task_id=? AND r.kind='run'
            AND json_extract(r.document,'$.contract_id')=? AND a.key=?
            AND json_extract(a.value,'$.sha256')=? AND json_extract(r.document,'$.verification.status')!='failed'
            AND (r.id=? OR EXISTS (SELECT 1 FROM planning_records review
                 WHERE review.task_id=r.task_id AND review.kind='run_review'
                   AND json_extract(review.document,'$.run_id')=r.id
                   AND json_extract(review.document,'$.status')='accepted'))""",
            (task, run['contract_id'], key, version, run_id))
        fields = [(t['pointer'], {t['node_id']}) for t in targets_of(contract) if t['artifact_id'] == key]
        terms = concepts(' '.join([key, artifact.get('resource_id') or ''] +
                                  [p + ' ' + next(iter(nodes)) for p, nodes in fields]))
        outputs.append(dict(task=task, artifact=key, resource=artifact.get('resource_id'), version=version,
                            seq=first['seq'], fields=fields, terms=terms,
                            valid=run['verification']['status'] != 'failed' and not run['exposure_increases']))
    return connect(outputs, records)


def connect(outputs, records):
    """Propagate only through a verified computation bound to a particular output."""
    edges = []
    owners = defaultdict(set)
    for source in outputs:
        owners[source['resource'], source['version']].add(source['task'])
    for row in records:
        contract, result = row['contract'], row['result']
        forwarded = defaultdict(lambda: defaultdict(set))
        for item in contract['inputs']:
            identity = item.get('resource_id')
            terms = concepts(item['id'] + ' ' + contract['goal'])
            for source in outputs:
                same = item['sha256'] == source['version']
                bound = bool(identity and identity == source['resource'])
                common = sorted(terms & source['terms'])
                if not (same or bound or common):
                    continue
                if len(edges) >= MAX_EDGES:
                    return dict(edges=[], truncated=True)
                ambiguous = bound and same and len(owners[identity, item['sha256']]) > 1
                confirmed = (bound and same and not ambiguous and source['valid'] and source['seq'] and row['seq']
                             and source['seq'] < row['seq']
                             and result.get('inputs', {}).get(item['id']) == item['sha256']
                             and any(v['input'] == item['id'] for v in row['evidence'].get('files', {}).values()))
                reason = ('observed' if confirmed else 'ambiguous' if ambiguous else
                          'version_changed' if bound and not same else
                          'unverified' if bound else 'content_only' if same else 'semantic')
                used, selectors, mapped, receipt = set(), [], {}, False
                if confirmed:
                    used, selectors, mapped, receipt = projections(contract, row['evidence'], item['id'], source['fields'])
                    for key, values in mapped.items():
                        for pointer, checks in values:
                            forwarded[key][pointer].update(checks)
                edges.append(dict(producer=source['task'], artifact=source['artifact'], consumer=row['task'],
                                  input=item['id'], reason=reason, checks=sorted(used), projections=selectors,
                                  concepts=common, operation=receipt, calculations=sorted(mapped)))
        for artifact in contract['artifacts']:
            key = artifact['id']
            version = result.get('artifacts', {}).get(key, {}).get('sha256')
            if artifact.get('resource_id') and version:
                owners[artifact['resource_id'], version].add(row['task'])
                if key not in forwarded:
                    continue
                outputs.append(dict(task=row['task'], artifact=key, resource=artifact['resource_id'],
                                    version=version, seq=row['seq'], fields=list(forwarded[key].items()),
                                    terms=set(), valid=True))
    return dict(edges=edges, truncated=False)


def integrate(policy, objectives, report):
    """Cross-task names stay in the admin graph. Only local opaque aliases enter a case."""
    if report['truncated']:
        return objectives, dict(count=0, truncated=True)
    inferred = defaultdict(set)
    for edge in report['edges']:
        if edge['reason'] == 'observed' and edge['checks'] and edge['consumer'] not in objectives.future:
            alias = 'auto-' + fingerprint(edge['consumer'])[:16]
            inferred[alias].update(edge['checks'])
    if len(inferred) > 32 or inferred.keys() & objectives.future.keys():
        return objectives, dict(count=0, truncated=True)
    future = {**objectives.future, **{k: frozenset(v) for k, v in inferred.items()}}
    snapshot = dict(count=len(inferred), truncated=False,
                    digest=fingerprint({k: sorted(v) for k, v in sorted(inferred.items())}))
    if not inferred:
        return objectives, snapshot
    weights = (policy.completion, policy.propagation, policy.future)
    return replace(objectives, future=future, weights=tuple(w / sum(weights) for w in weights)), snapshot
