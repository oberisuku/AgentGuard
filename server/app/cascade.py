"""Recover versioned numeric drafts from uploaded evidence. No host writes or approvals."""
from __future__ import annotations

import base64
import json
from collections import defaultdict
from graphlib import TopologicalSorter

from fastapi import HTTPException
from pydantic import Field

from . import dependencies as dag, lineage, live_recheck as live
from .permission_reviews import one
from .planning import Candidate, Contract, Evidence, MAX_EVIDENCE, Model, Run, decode, feasibility, verify_run
from .repair import patch_json


class Upload(Model):
    run_id: str = Field(min_length=1, max_length=64)
    inputs: list[Evidence] = Field(default_factory=list, max_length=8)
    artifacts: list[Evidence] = Field(min_length=1, max_length=8)


class Recovery(Model):
    snapshot: str = Field(pattern=r'^[0-9a-f]{64}$')
    uploads: list[Upload] = Field(min_length=1, max_length=16)


def require(ok, message):
    if not ok:
        raise HTTPException(409, dict(code='E_RECOVERY_REVIEW', message=message))


async def prepare(db, task, run_id):
    graph = await lineage.discover(db, task, run_id)
    if graph is None:
        raise HTTPException(404, 'E_PLAN_NOT_FOUND')
    require(not graph['truncated'], '依赖范围超出上限，请分批核对。')
    incoming = {task: {}}
    for edge in graph['edges']:
        if edge['reason'] == 'observed' and edge['checks']:
            links = incoming.setdefault(edge['consumer'], {})
            require(edge['input'] not in links, '同一输入存在多个来源，请核对版本。')
            links[edge['input']] = (edge['producer'], edge['artifact'])
    require(len(incoming) <= 16, '一次最多恢复 16 个任务。')
    records, steps = {}, []
    for name, links in incoming.items():
        selected = run_id if name == task else None
        row = await one(db, """SELECT r.id,r.document,c.document AS policy,c.id AS cid,
            v.document AS state,v.id AS vid,created.document AS creation,p.document AS candidate
            FROM planning_records r JOIN planning_records c
              ON c.task_id=r.task_id AND c.id=json_extract(r.document,'$.contract_id') AND c.kind='contract'
            JOIN planning_records p ON p.task_id=r.task_id AND p.kind='candidate'
              AND p.id=json_extract(r.document,'$.candidate_id') AND json_extract(p.document,'$.contract_id')=c.id
            JOIN planning_records a ON a.task_id=r.task_id AND a.kind='run_review'
              AND json_extract(a.document,'$.run_id')=r.id AND json_extract(a.document,'$.status')='accepted'
            JOIN verification_cases v ON v.run_id=r.id AND v.task_id=r.task_id AND v.contract_id=c.id
            JOIN verification_audit created ON created.case_id=v.id AND created.task_id=v.task_id
              AND created.action='created'
            WHERE r.task_id=? AND r.kind='run' AND (? IS NULL OR r.id=?)
            AND (? IS NOT NULL OR c.rowid=(SELECT MAX(rowid) FROM planning_records
                 WHERE task_id=r.task_id AND kind='contract'))
            ORDER BY a.rowid DESC LIMIT 1""", (name, selected, selected, selected))
        require(row, '需要已验收且保留计算依据的任务版本。')
        contract = Contract.model_validate_json(row['policy'])
        policy = contract.verification
        require(policy and policy.recheck and policy.impact != 'publication',
                '仅支持已配置数值复验的非发布任务。')
        document = json.loads(row['document'])
        require(not document['exposure_increases'], '原执行存在权限变化，请先人工核对。')
        records[name] = dict(contract=contract, links=links, run_id=row['id'], document=document,
                             candidate=Candidate.model_validate_json(row['candidate']),
                             baseline=json.loads(row['state']).get('dependency_baseline'),
                             anchors=json.loads(row['creation']).get('dependency_anchors'),
                             scope=(name, row['vid'], row['id'], row['cid']))
        steps.append(dict(task=name, run_id=row['id'], inputs=[v.id for v in contract.inputs if v.id not in links],
                          artifacts=[v.id for v in contract.artifacts], links=links))
    return dict(steps=steps, snapshot=dag.fingerprint(steps)), records


def encode(key, data):
    return Evidence(id=key, content_base64=base64.b64encode(data).decode('ascii'))


def revise(record, inputs, originals):
    contract = record['contract']
    policy = contract.verification
    config = policy.recheck
    graph = policy.dependency_graph
    bindings = {spec.id: spec.input_id for spec in policy.requirements if spec.source == 'file' and spec.input_id}
    bound = {bindings.get(n.evidence_id) for n in graph if n.evidence_id}
    require(all(item.id in bound or dag.digest(inputs[item.id]) == item.sha256 for item in contract.inputs),
            '变更的输入尚未关联核验字段，请人工核对。')
    files = {key: inputs[source] for key, source in bindings.items()}
    values, rows = dag.evaluate(graph, {k: (dag.digest(raw), raw) for k, raw in files.items()},
                                record['baseline'], anchors=record['anchors'], scope=record['scope'])
    require(len(values) == len(graph), '缺少列、输入格式错误或数据超出核验范围。')
    nodes = {n.id: n for n in graph}
    _, sources, _ = live.prepare(graph, config)
    changed = {r['id'] for r in rows if r['status'] == 'recomputed' and 'value' in r}
    targets = {t.node_id: t for t in config.targets}
    require(changed <= targets.keys(), '存在未绑定成果字段的计算变化，请人工处理。')
    require(len(changed) <= config.budget, '受影响指标超过复验预算，请调整契约后重试。')
    edits = defaultdict(dict)
    expected = {}
    for key, target in targets.items():
        value = str(values[key]['value'])
        number = live._number(value)
        expected[key] = dag.fingerprint(str(number))
        if key in changed:
            require(live.replay(sources[key], nodes[key].kind, files) == number, '独立核算存在分歧。')
            edits[target.artifact_id][target.pointer] = value
    outputs = {key: patch_json(raw, edits[key]) if key in edits else raw for key, raw in originals.items()}
    require(live.claims(config, outputs) == expected, '成果包含未核实的数值，停止生成。')
    # The console binds the candidate to the new contract on import.
    draft = contract.model_copy(deep=True)
    for item in draft.inputs:
        item.sha256 = dag.digest(inputs[item.id])
    candidate = record['candidate'].model_copy(update=dict(
        contract_id='select-contract-in-console', input_versions={i.id: i.sha256 for i in draft.inputs}))
    require(not feasibility(draft, candidate), '原候选路径与新契约不匹配，请人工核对。')
    run = Run(candidate_id=record['document']['candidate_id'], initial_state_sha256=draft.initial_state_sha256,
              inputs=[encode(k, raw) for k, raw in inputs.items()],
              artifacts=[encode(k, raw) for k, raw in outputs.items()])
    check = verify_run(draft, run)
    require(check['status'] != 'failed', '新版本未通过原有格式或数据验收条件，请人工核对。')
    return outputs, dict(contract=draft.model_dump(exclude_none=True),
                         candidate=candidate.model_dump(exclude_none=True),
                         artifacts=[a.model_dump() for a in run.artifacts],
                         recomputed=sorted(changed), reused=sorted(targets.keys() - changed),
                         updated=sorted(k for k, raw in outputs.items() if raw != originals[k]))


def recover(plan, records, body):
    require(plan['snapshot'] == body.snapshot, '依赖或版本已变化，请重新加载。')
    uploads = {entry.run_id: entry for entry in body.uploads}
    require(len(uploads) == len(body.uploads) and uploads.keys() == {r['run_id'] for r in records.values()},
            '请按当前依赖图提供完整的原文件。')
    parents = {name: {v[0] for v in rec['links'].values()} for name, rec in records.items()}
    order = TopologicalSorter(parents)
    order.prepare()
    outputs, steps = {}, []
    while order.is_active():
        for name in order.get_ready():
            rec = records[name]
            upload = uploads[rec['run_id']]
            originals, inputs = decode(upload.artifacts), decode(upload.inputs)
            old = rec['document']['verification']
            require({k: dag.digest(raw) for k, raw in originals.items()} ==
                    {k: meta['sha256'] for k, meta in old['artifacts'].items()}, '原成果与验收版本不一致。')
            require(inputs.keys() == old['inputs'].keys() - rec['links'].keys(), '输入文件不完整。')
            if rec['links']:
                require(all(dag.digest(raw) == old['inputs'][k] for k, raw in inputs.items()),
                        '其他输入也已变化，请分别核对。')
                for key, (parent, artifact) in rec['links'].items():
                    inputs[key] = outputs[parent][artifact]
            require(sum(map(len, inputs.values())) + sum(map(len, originals.values())) <= MAX_EVIDENCE,
                    '文件超过单任务核验上限。')
            outputs[name], step = revise(rec, inputs, originals)
            steps.append(dict(task=name, run_id=rec['run_id'], **step))
            order.done(name)
    return dict(status='needs_review', snapshot=plan['snapshot'], steps=steps)


async def preview(db, task, run_id, body=None):
    try:
        plan, records = await prepare(db, task, run_id)
        if body is None:
            return plan
        return recover(plan, records, body)
    except live.INVALID_EVIDENCE:
        raise HTTPException(422, dict(code='E_RECOVERY_REVIEW', message='无法核实原文件或依赖关系，请检查上传内容。')) from None
