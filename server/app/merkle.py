"""Merkle 树实现——上下文完整性保护的核心数据结构。

什么是 Merkle 树（用大白话）：
  把一堆数据（这里是消息）排成叶子节点，每个叶子算一个哈希（SHA-256）。
  两个相邻叶子的哈希拼起来再算哈希，得到父节点。层层向上，最后得到一个
  "根哈希"（root hash）。

  关键性质：
  1. 任一叶子改动 → 它的哈希变 → 父节点变 → ... → 根哈希变。
     所以只要比对根哈希，就知道"上下文有没有被改过"。
  2. 从根到叶逐层比对，能定位到具体哪条消息被改。
  3. 哈希是单向的，不能从根哈希反推内容，不泄露上下文。

在我们的系统里，每个会话（session_id）维护一棵 Merkle 树。
每次 Agent 新增消息，就把消息加到树里，算新根哈希存到审计库。
之后如果发现根哈希和存的对不上，就说明上下文被篡改了。

实现说明：
  这里用最朴贵的"按顺序两两配对"建树，叶子数不是 2 的幂时最后一层保留奇数节点。
  对 demo 完全够用。生产可考虑 RFC 6962 那样的标准 Merkle。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .models import Message


def _hash(data: bytes) -> str:
    """SHA-256，返回十六进制字符串。"""
    return hashlib.sha256(data).hexdigest()


def message_hash(msg: Message) -> str:
    """对一条消息算哈希。

    注意：要先序列化成确定的字节串（同样的消息永远算出同样的哈希）。
    用 sort_keys=True 避免字典顺序不同导致哈希不同。
    """
    # Pydantic v2 的 model_dump() 把模型转 dict
    payload = msg.model_dump(mode="json")
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return _hash(raw)


@dataclass
class MerkleNode:
    """树节点。叶子节点的 left/right 为 None。"""
    hash: str
    left: "MerkleNode | None" = None
    right: "MerkleNode | None" = None
    # 仅叶子节点有：对应的消息索引，便于定位。
    leaf_index: int | None = None


@dataclass
class MerkleTree:
    """一棵 Merkle 树。

    用法：
      tree = MerkleTree()
      tree.add(message1)
      tree.add(message2)
      root = tree.root_hash()  # 当前根哈希
    """
    leaves: list[MerkleNode] = field(default_factory=list)

    def add(self, msg: Message) -> None:
        """加一条消息作为新叶子。"""
        h = message_hash(msg)
        self.leaves.append(MerkleNode(hash=h, leaf_index=len(self.leaves)))

    def root_hash(self) -> str:
        """计算当前根哈希。空树返回空串占位。"""
        if not self.leaves:
            return ""
        level: list[MerkleNode] = list(self.leaves)
        while len(level) > 1:
            next_level: list[MerkleNode] = []
            i = 0
            while i < len(level):
                left = level[i]
                right = level[i + 1] if i + 1 < len(level) else None
                # 父节点哈希 = SHA256(左哈希 + 右哈希)；右为空时只哈希左。
                combined = left.hash + (right.hash if right else "")
                parent = MerkleNode(
                    hash=_hash(combined.encode("utf-8")),
                    left=left,
                    right=right,
                )
                next_level.append(parent)
                i += 2
            level = next_level
        return level[0].hash

    def verify(self, expected_root: str) -> tuple[bool, list[int]]:
        """校验当前根哈希是否等于期望值。

        返回 (是否一致, 被篡改的叶子索引列表)。
        篡改定位是简化版：直接重算每个叶子的哈希和"加进来时"的哈希比对——
        因为我们存的就是加进来时的哈希。若要严格 Merkle 证明，需存各层中间哈希。
        demo 这样够用，且更直观。
        """
        actual = self.root_hash()
        ok = actual == expected_root
        # 这里无法仅凭根哈希定位到具体叶子，需要外部配合逐叶比对。
        # 简化：返回空列表，定位逻辑在 audit 层用"逐消息重算"实现。
        return ok, []

    def to_dict(self) -> dict:
        """序列化成 JSON 可存的形式。"""
        return {"leaves": [n.hash for n in self.leaves]}