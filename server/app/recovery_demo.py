"""Public, stateless CSV workshop. Fixed in-memory contracts, no member data or host actions."""
from __future__ import annotations

import base64
import csv
import io
import json
import re
from functools import lru_cache
from zipfile import ZipFile

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from . import cascade, dependencies as dag
from .planning import Candidate, Contract, decode

router = APIRouter()
PRODUCTS = ('蓝牙耳机', '运动手环')
STOCK = (40, 80)
HEADER = ('渠道', *PRODUCTS)
ORDER = ('商品', '补货数量')
NO_STORE = {'Cache-Control': 'no-store'}


def table(*rows):
    out = io.StringIO(newline='')
    csv.writer(out).writerows(rows)
    return out.getvalue().encode('utf-8-sig')


ORIGINAL = table(HEADER, ('门店', 100, 200), ('线上', 20, 30))
SUPPLEMENT = table(HEADER, ('门店', 150, 200), ('线上', 20, 30))


def columns(raw, header):
    try:
        data = dag.parse('csv', raw)
    except (ValueError, csv.Error):
        raise HTTPException(422, '请使用 UTF-8 CSV，保留原表的列名和列数。') from None
    if tuple(data) != header:
        raise HTTPException(422, '表头应为「' + '、'.join(header) + '」。')
    names = data[header[0]]
    if not 1 <= len(names) <= 50 or len(set(names)) != len(names) or any(
            not re.fullmatch(r'[\w一-龥]{1,24}', label) for label in names):
        raise HTTPException(422, '请填写 1 至 50 行不重复的名称，仅使用汉字、字母、数字或下划线。')
    for key in header[1:]:
        for i, value in enumerate(data[key], 2):
            if not re.fullmatch('[0-9]{1,5}' if header == HEADER else '[0-9]{1,7}', value):
                raise HTTPException(422, f'第 {i} 行的「{key}」缺失或超出范围，请填写非负整数。')
    return data


def baseline(task, source, output, links):
    """Pin the original ledger and its two independent product calculations."""
    first = task == 'sales'
    graph, targets = [], []
    for product in PRODUCTS:
        key = product + '明细'
        graph.extend([dict(id=key, kind='csv' if first else 'json', evidence_id='file',
                           selector=product if first else '/' + product),
                      dict(id=product, kind='sum' if first else 'shortfall', depends_on=[key])])
        targets.append(dict(node_id=product, artifact_id=task, pointer='/' + product + ('/0' if first else '')))
    version = dag.digest(source)
    contract = Contract(
        case_id=task, goal='按渠道汇总销量' if first else '按销售月报扣减库存',
        initial_state_sha256=version, max_horizon_seconds=60,
        inputs=[dict(id='source', sha256=version)], artifacts=[dict(id=task, format='json')],
        units=[dict(id='source', description='样表', weight_key='file', operations=['read'])],
        scopes=[dict(id='sample', units=['source'])],
        criteria=[dict(id='type', description='核对单据类型', kind='json_equal',
                       artifact_id=task, pointer='/type', expected=task)],
        verification=dict(impact='draft', max_model_calls=0, max_supplements=1, escalation_owners=['demo'],
                          requirements=[dict(id='file', source='file', input_id='source', include_text=True,
                                             path='/sample/' + task, question='核对输入版本', max_age_seconds=60)],
                          dependency_graph=graph, recheck=dict(budget=2, targets=targets)))
    plan = Candidate(contract_id=task, title=contract.goal, steps=contract.goal, execution_cost=1,
                     input_versions={'source': version}, artifact_ids=[task], criterion_plan={'type': '核对单据类型'})
    values = dag.seed(contract, {'source': source})
    scope = ('sample', task, version)
    pins = dag.pin(contract.verification.dependency_graph, values, scope)
    verification = dict(inputs={'source': version}, artifacts={task: dict(sha256=dag.digest(output))})
    return dict(run_id=task, links=links, contract=contract, candidate=plan, scope=scope,
                document=dict(candidate_id=task, verification=verification), baseline=values, anchors=pins)


@lru_cache(maxsize=1)
def originals():
    data = columns(ORIGINAL, HEADER)
    totals = {p: sum(map(int, data[p])) for p in PRODUCTS}
    sales = dict(type='sales', **{p: [totals[p], stock] for p, stock in zip(PRODUCTS, STOCK)})
    order = dict(type='order', **{p: max(totals[p] - stock, 0) for p, stock in zip(PRODUCTS, STOCK)})
    report, ticket = (json.dumps(x, ensure_ascii=False).encode() for x in (sales, order))
    records = dict(sales=baseline('sales', ORIGINAL, report, {}),
                   order=baseline('order', report, ticket, {'source': ('sales', 'sales')}))
    return records, report, ticket, totals, order


def order_file(order):
    return table(ORDER, *((p, order[p]) for p in PRODUCTS))


def reconcile(raw, submitted=None):
    data = columns(raw, HEADER)
    records, report, ticket, original_sales, original_order = originals()
    old = original_order
    if submitted is not None:
        rows = columns(submitted, ORDER)
        old = dict(zip(rows['商品'], map(int, rows['补货数量'])))
        if old.keys() != set(PRODUCTS):
            raise HTTPException(422, '请保留补货单中的两种商品，每种商品一行。')
    snapshot = dag.fingerprint([dag.digest(report), dag.digest(ticket)])
    body = cascade.Recovery(snapshot=snapshot, uploads=[
        cascade.Upload(run_id='sales', inputs=[cascade.encode('source', raw)],
                       artifacts=[cascade.encode('sales', report)]),
        cascade.Upload(run_id='order', artifacts=[cascade.encode('order', ticket)])])
    steps = cascade.recover(dict(snapshot=snapshot), records, body)['steps']
    revised = [json.loads(decode([cascade.Evidence(**s['artifacts'][0])])[s['task']]) for s in steps]
    sales, order = revised
    lines = []
    for p, stock in zip(PRODUCTS, STOCK):
        total = sum(map(int, data[p]))
        if sales[p] != [total, stock] or order[p] != max(0, total - stock):
            raise HTTPException(409, '复核不一致，已暂停导出。')
        lines.append(dict(product=p, stock=stock, previous=original_sales[p], sales=total,
                          submitted=old[p], required=order[p], delta=order[p] - old[p],
                          sales_reused=p in steps[0]['reused'], order_reused=p in steps[1]['reused']))
    files = {'渠道销量.csv': raw, '待核补货单.csv': submitted if submitted is not None else order_file(old),
             '销售月报.csv': table(('商品', '销量', '现存量'), *((p, *sales[p]) for p in PRODUCTS)),
             '补货单.csv': order_file(order)}
    hashes = {name: dag.digest(content) for name, content in files.items()}
    result = dict(version=dag.fingerprint(hashes), sha256=hashes, rows=lines, channels=len(data['渠道']),
                  matches=all(not line['delta'] for line in lines),
                  tasks=[{k: s[k] for k in ('task', 'recomputed', 'reused')} for s in steps])
    return result, files


def download(content, name, mime='text/csv'):
    return Response(content, media_type=mime, headers={**NO_STORE, 'Content-Disposition': f'attachment; filename="{name}"'})


@router.get('/demo/recovery')
def sample(file: str = 'sales'):
    samples = {'sales': ORIGINAL, 'supplement': SUPPLEMENT, 'order': order_file(originals()[4])}
    if file not in samples:
        raise HTTPException(404, '没有这份样表。')
    return download(samples[file], file + '.csv')


@router.post('/demo/recovery')
async def process(request: Request, export: str = ''):
    payload = bytearray()
    async for part in request.stream():
        if len(payload) + len(part) > 24 * 1024:
            raise HTTPException(413, '单个 CSV 文件不能超过 8 KiB。')
        payload.extend(part)
    try:
        body = json.loads(payload, object_pairs_hook=dag.unique_object)
        if not isinstance(body, dict) or set(body) - {'sales', 'order'} or 'sales' not in body:
            raise ValueError
        inputs = {k: base64.b64decode(v, validate=True) for k, v in body.items()}
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, '请重新选择 CSV 文件。') from None
    result, files = reconcile(inputs['sales'], inputs.get('order'))
    if not export:
        return JSONResponse(result, headers=NO_STORE)
    if request.headers.get('if-match') != '"' + result['version'] + '"':
        raise HTTPException(409, '单据已变化，请重新核对。')
    if export == 'order':
        return download(files['补货单.csv'], 'order-' + result['version'][:10] + '.csv')
    if export != 'bundle':
        raise HTTPException(422, '请选择补货单或核对记录。')
    buffer = io.BytesIO()
    with ZipFile(buffer, 'w') as archive:
        for name, file in files.items():
            archive.writestr(name, file)
        archive.writestr('核对记录.json', json.dumps(result, ensure_ascii=False, indent=2).encode())
    return download(buffer.getvalue(), 'recovery-' + result['version'][:10] + '.zip', 'application/zip')
