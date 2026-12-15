import sys,json,hashlib
from pathlib import Path
here=Path(__file__).resolve().parent
server=here.parents[2]
sys.path.insert(0,str(server))
from app import live_recheck, repair
from app.planning import Contract, pointer
src=server/'examples/planning/recovery'
contract=Contract.model_validate_json((src/'contract-repair.json').read_bytes())
policy=contract.verification
graph=policy.dependency_graph
target,=policy.recheck.targets
node=next(n for n in graph if n.id==target.node_id)
_,sources,_=live_recheck.prepare(graph,policy.recheck)
csv=(src/'sales.csv').read_bytes()
if hashlib.sha256(csv).hexdigest()!=contract.inputs[0].sha256:
    sys.exit("源文件版本已变，请先核对验收契约。")
def calculate():
    return live_recheck.replay(sources[node.id],node.kind,{'sales':csv})
def read(raw):
    return pointer(json.loads(raw),target.pointer)
print("AgentGuard  |  销售报告 · 本地核验")
print("数据版本匹配  ·  sales.csv")
print(csv.decode('utf-8-sig').strip())
original=(src/'report-error.json').read_bytes()
expected=calculate()
print(f"\n报告合计    {read(original)} 万元")
print(f"独立复算    {expected} 万元")
if expected==read(original):sys.exit("数值一致，无需修订。")
print(f"发现差异    {expected-read(original)} 万元  ·  暂不通过")
if '--repair' not in sys.argv:sys.exit()
if not policy.recheck.repair or not policy.recheck.repair.max_attempts:sys.exit("契约未允许修订")
draft=repair.patch_json(original,{target.pointer:str(expected)})
if read(draft)!=calculate() or repair.patch_json(draft,{target.pointer:str(read(original))})!=original:
    sys.exit("复核失败，未保存")
out=here/'report-draft.json'
if out.exists() and out.read_bytes()!=draft:sys.exit("已有不同草稿，请先核对")
if not out.exists():out.write_bytes(draft)
print(f"\n修订草稿    {target.pointer}  {read(original)} → {read(draft)} 万元")
print("数值复核通过  ·  其余字段未改动  ·  原报告保留")
print("待人工确认  ·  负责人和金额单位")
