"""Prepare a local CodeArts sales task in a new directory. No Hub calls or grants."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))

from app.dependencies import digest
from app.planning import Candidate, Contract, feasibility


def prepare(folder, session):
    folder = Path(folder).resolve()
    examples = ROOT / 'server/examples/planning'
    sales = (examples / 'recovery/sales.csv').read_bytes()
    initial = (examples / 'initial-state.json').read_bytes()
    paths = {k: str(folder / name) for k, name in (
        ('initial', 'initial-state.json'), ('sales', 'sales.csv'),
        ('draft', 'report.json'), ('revision', 'report-revised.json'))}
    graph = [dict(id='金额列', kind='csv', evidence_id='sales', selector='金额'),
             dict(id='产品列', kind='csv', evidence_id='sales', selector='产品'),
             dict(id='销售合计', kind='sum', depends_on=['金额列']),
             dict(id='明细行数', kind='count', depends_on=['产品列'])]
    policy = dict(impact='draft', max_supplements=4, max_model_calls=0, escalation_owners=['admin'],
                  requirements=[dict(id='sales', source='file', agent='codearts', input_id='sales',
                                     path=paths['sales'], include_text=True, max_age_seconds=300,
                                     question='核对当前销售表版本')],
                  dependency_graph=graph, recheck=dict(budget=2, targets=[
                      dict(node_id='销售合计', artifact_id='report', pointer='/total'),
                      dict(node_id='明细行数', artifact_id='report', pointer='/rows')]))
    contract = Contract(case_id='codearts-sales', goal='按销售表生成 JSON，total 为金额合计，rows 为不含表头的明细行数，unit 填写万元。',
        initial_state_sha256=digest(initial), inputs=[dict(id='sales', sha256=digest(sales))],
        artifacts=[dict(id='report', format='json')], max_horizon_seconds=600,
        delivery=dict(session_id=session, initial_path=paths['initial'], draft_path=paths['draft'],
                      revision_path=paths['revision']),
        criteria=[dict(id='unit', description='报表使用万元', kind='json_equal', artifact_id='report',
                       pointer='/unit', expected='万元')],
        units=[dict(id=k, description=path, weight_key='input' if k in ('sales', 'initial') else 'output',
                    operations=['read'] if k in ('sales', 'initial') else ['read', 'write'])
               for k, path in paths.items()],
        scopes=[dict(id=k, units=[k]) for k in paths], verification=policy)
    proposal = Candidate(contract_id='select-contract-in-console', title='销售明细汇总与复核',
        steps='读取初始状态和销售表，写入新文件，按复核反馈对错项单独修订。',
        input_versions={'sales': digest(sales)}, artifact_ids=['report'], execution_cost=1,
        criterion_plan={'unit': '核对报告中的金额单位'},
        grants=[dict(scope_id=u.id, operation=op, start=0, end=300)
                for u in contract.units for op in u.operations])
    if feasibility(contract, proposal):
        raise ValueError('Inconsistent example contract')
    folder.mkdir(exist_ok=False)
    for name, content in (('sales.csv', sales), ('initial-state.json', initial)):
        (folder / name).write_bytes(content)
    for name, obj in (('contract.json', contract), ('candidate.json', proposal)):
        (folder / name).write_text(json.dumps(obj.model_dump(exclude_none=True), indent=2, ensure_ascii=False),
                                   encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('new_directory', type=Path)
    parser.add_argument('session_id')
    args = parser.parse_args()
    prepare(args.new_directory, args.session_id)
    print(args.new_directory.resolve())
