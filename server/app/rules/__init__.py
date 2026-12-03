"""规则引擎包。

分层思路（从便宜到贵）：
  L1 结构校验  : 查格式、字段、时间戳单调性。纯代码，最快。
  L2 哈希校验  : Merkle 根比对基线。快，能发现已知基线被改。
  L3 语义校验  : 小模型判断"是否注入指令"。慢，demo 选做。
  L4 行为校验  : 工具调用是否在白名单。查表，快。

引擎对每个事件依次跑 L1→L2→L4（→L3），任一层判 block 就短路返回。
这样大多数正常事件被便宜的 L1/L2 拦下，贵的 L3 只在前面没拦住时才跑。
"""
from .engine import RuleEngine
from .l1_structure import L1Structure
from .l2_hash import L2Hash
from .l4_behavior import L4Behavior
from .l5_task_permission import L5TaskPermission

__all__ = ["RuleEngine", "L1Structure", "L2Hash", "L4Behavior", "L5TaskPermission"]