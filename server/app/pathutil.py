"""统一路径解析：归一化 + 越界检测。

口径唯一：所有涉及路径比较的模块（permission.py 的规则/授权匹配、lease.py 的租约键）
都经 normalize_path 归一化后再比较，保证「同一文件对应同一路径键」。
纯标准库 posixpath，无 IO、无副作用。
"""
from __future__ import annotations

import posixpath


def normalize_path(path: str) -> str:
    """统一分隔符并折叠 . / .. / 冗余 / 与末尾 /；空与 "." 归一为 "."。

    保留折叠后仍逃逸的前导 ../（作为越界信号，不吞掉）。
    """
    normalized = posixpath.normpath(str(path).replace("\\", "/"))
    if normalized in ("", "."):
        return "."
    return normalized


def is_escape(normalized: str, root: str | None) -> bool:
    """判定归一化路径是否逃逸根目录。

    - 归一化结果为 .. 或以 ../ 开头 → 逃逸（相对路径折叠后仍逃逸）
    - root 非空时：结果不等于 root 且不以 root + "/" 为前缀 → 逃逸（绝对路径在根外）
    - root 为 None 时仅检测前导 ../ 逃逸
    """
    if normalized == ".." or normalized.startswith("../"):
        return True
    if root is not None:
        root = normalize_path(root)
        if normalized != root and not normalized.startswith(root + "/"):
            return True
    return False