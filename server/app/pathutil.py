"""统一路径解析：归一化 + 规范资源身份 + 越界检测。

口径唯一：所有涉及路径比较的模块（permission.py 的规则/授权匹配、
lease.py 的租约键）都必须使用同一个「规范身份」生成函数，保证
「同一文件对应同一个身份」，且裁决、授权写入、租约三处不会各算各的。

本模块分两层：
1. 旧接口 ``normalize_path`` / ``is_escape``：保持原签名与输出不变，
   供既有测试与回滚分支使用；
2. 新接口 ``canonicalize`` / ``is_within`` / ``resolve_path_context``：
   显式区分客户端操作系统（Windows / POSIX），不再由服务端 ``posixpath``
   单方面猜测客户端路径语义。

设计约束（R-1 / F-002、M1、M1a、M2、M3）：
- 盘符绝对路径（``C:\\work\\a.txt``）不得被拼进任务根；
- 无 ``client_os`` 时不默认 posix，宁可拒绝（``E_PATH_CONTEXT_REQUIRED``）；
- 声明 OS 与路径形态冲突时拒绝（``E_PATH_OS_MISMATCH``）；
- 文件系统根（``/``、``C:\\``）下不得使用 ``root + "/"`` 做前缀比较，
  否则根下所有路径都会被误判为逃逸。

纯标准库，无 IO、无网络、O(路径长度)。
"""
from __future__ import annotations

import ntpath
import posixpath
import re
from dataclasses import dataclass
from typing import Optional

# ---------------------------------------------------------------------------
# 错误码：与 design 2.2.1 的错误码表保持一致，便于 REST/WS 直接透传。
# ---------------------------------------------------------------------------
E_PATH_CONTEXT_REQUIRED = "E_PATH_CONTEXT_REQUIRED"
E_PATH_OS_MISMATCH = "E_PATH_OS_MISMATCH"
E_PATH_DRIVE_RELATIVE = "E_PATH_DRIVE_RELATIVE"
E_PATH_UNRESOLVED = "E_PATH_UNRESOLVED"
E_PATH_ESCAPE = "E_PATH_ESCAPE"

_WINDOWS_ALIASES = {"windows", "win32", "nt", "ntfs"}
_POSIX_ALIASES = {"posix", "linux", "unix", "darwin", "macos"}

# 盘符：C: / d:
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
# 盘符相对：C:foo（有盘符但不跟分隔符），语义不确定，直接拒绝
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:(?![\\/])")
# UNC：\\server\share
_UNC_RE = re.compile(r"^\\\\[^\\]+\\[^\\]+")
# Windows 设备前缀：\\?\ / \\.\（可能后接 UNC\）
_WIN_DEVICE_RE = re.compile(r"^\\\\[?.]\\")


@dataclass(frozen=True)
class PathContext:
    """一次路径裁决所需的系统上下文。

    ``os_family`` 必须由调用方显式给出（来自请求 / 会话绑定 / 任务），
    不做默认值；``workspace_root`` 用于解析相对路径。
    """

    os_family: str
    workspace_root: Optional[str] = None
    host: Optional[str] = None


@dataclass(frozen=True)
class PathError:
    """可预测的路径错误；调用方据此返回 422/403 与错误码。"""

    error_code: str
    message: str


@dataclass(frozen=True)
class CanonicalResource:
    """规范资源：同一个文件在裁决 / 授权 / 租约三处共用的身份。

    字段说明：
    - ``identity``：比较键，含 OS 前缀（``win32://`` / ``posix://``）；
    - ``path``：展示路径（统一使用 ``/`` 分隔符，保留原始大小写）；
    - ``escaped``：相对路径折叠后仍越界（以 ``..`` 开头）；
    - ``unresolved``：空路径 / 无工作区根，无法形成确定身份；
    - ``error_code``：非空时表示不应继续裁决。
    """

    identity: str
    path: str
    os_family: str
    is_absolute: bool
    escaped: bool
    unresolved: bool
    error_code: Optional[str] = None


# ---------------------------------------------------------------------------
# 旧接口：保持原样，禁止改签名或输出（既有 66 项测试依赖）。
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# 新接口：OS 语义判定
# ---------------------------------------------------------------------------
def normalize_os_family(value: Optional[str]) -> Optional[str]:
    """把客户端上报的 OS 名归一为 ``windows`` / ``posix``；未知返回 None。"""
    if value is None:
        return None
    lowered = str(value).strip().lower()
    if not lowered:
        return None
    if lowered in _WINDOWS_ALIASES:
        return "windows"
    if lowered in _POSIX_ALIASES:
        return "posix"
    return None


def detect_os_family(raw_path: str, declared: Optional[str] = None) -> Optional[str]:
    """返回路径所属 OS 族。

    规则：
    - 有声明时以声明为准（声明与形态是否冲突由 validate_os_consistency 判定）；
    - 无声明时，只有**明确的** Windows 特征（盘符 / UNC）才推断为 windows；
    - 其余（含反斜杠、前导 /）不在本函数猜测，返回 None，让调用方拒绝。
    """
    declared_norm = normalize_os_family(declared)
    if declared_norm is not None:
        return declared_norm

    raw = str(raw_path)
    if _DRIVE_RE.match(raw) or _UNC_RE.match(raw):
        return "windows"
    return None


def validate_os_consistency(raw_path: str, declared: Optional[str]) -> Optional[PathError]:
    """校验“声明的 OS”与“路径形态”是否一致。

    只在有声明时做冲突判定；无声明由 resolve_path_context 统一拒绝。
    返回 None 表示一致。
    """
    declared_norm = normalize_os_family(declared)
    if declared_norm is None:
        return None

    raw = str(raw_path)

    # 盘符相对（C:foo）优先报错，避免被后续规则误判为“正常相对路径”。
    if _DRIVE_RELATIVE_RE.match(raw):
        return PathError(E_PATH_DRIVE_RELATIVE, "盘符相对路径语义不确定，请使用绝对路径或去掉盘符")

    has_drive = bool(_DRIVE_RE.match(raw))
    has_unc = bool(_UNC_RE.match(raw))
    has_leading_slash = raw.startswith("/")

    # 同时含盘符与前导 /（例如 /C:/a）在任何 OS 下都是混合形态。
    if has_drive and has_leading_slash:
        return PathError(E_PATH_OS_MISMATCH, "路径同时含盘符与前导斜杠，OS 语义冲突")

    if declared_norm == "posix":
        if has_drive or has_unc:
            return PathError(E_PATH_OS_MISMATCH, "声明为 POSIX，但路径含盘符或 UNC")
        return None

    # declared_norm == "windows"
    if has_leading_slash and not has_drive:
        return PathError(E_PATH_OS_MISMATCH, "声明为 Windows，但路径是无盘符的 POSIX 根路径")
    return None


# ---------------------------------------------------------------------------
# 新接口：规范身份
# ---------------------------------------------------------------------------
def _strip_windows_device_prefix(raw: str) -> str:
    """剥离 \\?\ / \\.\ 设备前缀；保留 UNC 语义。

    ``\\\\?\\UNC\\server\\share\\a`` → ``\\\\server\\share\\a``
    ``\\\\?\\C:\\a`` → ``C:\\a``
    """
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[len("\\\\?\\UNC\\"):]
    if _WIN_DEVICE_RE.match(raw):
        return raw[4:]
    return raw


def _is_relative(raw: str, os_family: str) -> bool:
    if os_family == "windows":
        return not ntpath.isabs(raw)
    return not posixpath.isabs(raw)


def _canonicalize_windows(raw: str, ctx: PathContext) -> CanonicalResource:
    raw = _strip_windows_device_prefix(raw)

    if _DRIVE_RELATIVE_RE.match(raw):
        return CanonicalResource(
            identity="", path=raw, os_family="windows",
            is_absolute=False, escaped=False, unresolved=True,
            error_code=E_PATH_DRIVE_RELATIVE,
        )

    # 相对路径必须拼到任务工作区根；没有根就无法形成确定身份。
    if not ntpath.isabs(raw):
        if not ctx.workspace_root:
            return CanonicalResource(
                identity="", path=raw, os_family="windows",
                is_absolute=False, escaped=False, unresolved=True,
                error_code=E_PATH_UNRESOLVED,
            )
        raw = ntpath.join(ctx.workspace_root, raw)

    normalized = ntpath.normpath(raw)
    # 形如 \work\a（有根无盘符）在 Windows 上语义不确定（相对当前盘符）。
    drive, _ = ntpath.splitdrive(normalized)
    if not drive and not normalized.startswith("\\\\"):
        return CanonicalResource(
            identity="", path=normalized.replace("\\", "/"), os_family="windows",
            is_absolute=False, escaped=False, unresolved=True,
            error_code=E_PATH_UNRESOLVED,
        )

    display = normalized.replace("\\", "/")
    is_absolute = ntpath.isabs(normalized)
    escaped = (not is_absolute) and (display == ".." or display.startswith("../"))

    # 盘符统一大写，再 casefold 作为比较键；UNC 与盘符使用同一前缀。
    folded = display
    if _DRIVE_RE.match(folded):
        folded = folded[0].upper() + folded[1:]
    identity = "win32://" + folded.casefold()

    return CanonicalResource(
        identity=identity, path=display, os_family="windows",
        is_absolute=is_absolute, escaped=escaped, unresolved=False,
    )


def _canonicalize_posix(raw: str, ctx: PathContext) -> CanonicalResource:
    # POSIX 下反斜杠是合法文件名字符，strict 模式不做替换。
    if not posixpath.isabs(raw):
        if not ctx.workspace_root:
            return CanonicalResource(
                identity="", path=raw, os_family="posix",
                is_absolute=False, escaped=False, unresolved=True,
                error_code=E_PATH_UNRESOLVED,
            )
        # 工作区根也必须按 POSIX 解析；不要用 posixpath.join 吞掉根语义。
        raw = posixpath.join(ctx.workspace_root, raw)

    normalized = posixpath.normpath(raw)
    is_absolute = posixpath.isabs(normalized)
    escaped = (not is_absolute) and (normalized == ".." or normalized.startswith("../"))

    # POSIX 保留大小写（Linux 上 A.txt 与 a.txt 是不同的文件）。
    identity = "posix://" + normalized

    return CanonicalResource(
        identity=identity, path=normalized, os_family="posix",
        is_absolute=is_absolute, escaped=escaped, unresolved=False,
    )


def canonicalize(raw_path: str, ctx: PathContext) -> CanonicalResource:
    """把任意原始路径转换为规范资源身份。

    调用方必须提供服务端可验证的 ``PathContext``（来自请求 / 会话绑定 /
    任务登记）；没有 OS 来源时不生成身份、不默认 posix，返回
    ``E_PATH_CONTEXT_REQUIRED``，由调用方拒绝本次文件操作。
    """
    raw = str(raw_path if raw_path is not None else "")
    raw = raw.strip()

    # 空路径 / "." 不构成可裁决资源；文件操作应由调用方直接拒绝。
    if raw in ("", "."):
        return CanonicalResource(
            identity="", path=".", os_family=ctx.os_family or "",
            is_absolute=False, escaped=False, unresolved=True,
        )

    declared = normalize_os_family(ctx.os_family)
    if declared is None:
        # M1a：无任何 OS 来源时不得默认 posix；纯相对路径同样拒绝。
        return CanonicalResource(
            identity="", path=raw, os_family="",
            is_absolute=_DRIVE_RE.match(raw) is not None or raw.startswith("/"),
            escaped=False, unresolved=True,
            error_code=E_PATH_CONTEXT_REQUIRED,
        )

    consistency_error = validate_os_consistency(raw, declared)
    if consistency_error is not None:
        return CanonicalResource(
            identity="", path=raw, os_family=declared,
            is_absolute=_DRIVE_RE.match(raw) is not None or raw.startswith("/"),
            escaped=False, unresolved=True,
            error_code=consistency_error.error_code,
        )

    if declared == "windows":
        return _canonicalize_windows(raw, PathContext(
            os_family="windows", workspace_root=ctx.workspace_root, host=ctx.host,
        ))
    return _canonicalize_posix(raw, PathContext(
        os_family="posix", workspace_root=ctx.workspace_root, host=ctx.host,
    ))


def canonicalize_pattern(pattern: str, ctx: PathContext) -> str:
    """规范化权限规则 / 授权中的 glob 模式（只做字符串处理，不做 IO）。

    - Windows：分隔符统一为 /、盘符大写、整体 casefold；
    - POSIX：保留大小写与反斜杠字面语义；
    - 相对模式在提供工作区根时按根展开，否则保持相对（由调用方决定是否拒绝）。
    """
    raw = str(pattern if pattern is not None else "").strip()
    if not raw:
        return "."

    declared = normalize_os_family(ctx.os_family)
    if declared is None:
        return normalize_path(raw)

    if declared == "windows":
        converted = raw.replace("\\", "/")
        if _DRIVE_RE.match(converted):
            converted = converted[0].upper() + converted[1:]
        elif not converted.startswith("/"):
            if not ctx.workspace_root:
                # 相对模式没有工作区根：无法形成绝对身份，保持相对形态，
                # 这样不会误命中任何绝对 identity（安全默认不匹配）。
                return converted.casefold()
            converted = ntpath.join(ctx.workspace_root, converted).replace("\\", "/")
            if _DRIVE_RE.match(converted):
                converted = converted[0].upper() + converted[1:]
        return "win32://" + converted.casefold()

    # POSIX：反斜杠是字面字符，不替换；相对模式按根展开。
    if not posixpath.isabs(raw):
        if not ctx.workspace_root:
            return raw
        raw = posixpath.join(ctx.workspace_root, raw)
    return "posix://" + posixpath.normpath(raw)


# ---------------------------------------------------------------------------
# 新接口：根边界判定（M3：文件系统根特判）
# ---------------------------------------------------------------------------
def is_within(identity: str, root_identity: str) -> bool:
    """判断规范身份 ``identity`` 是否位于 ``root_identity`` 之内。

    判定顺序（与 design 2.1.4 B 一致）：
    1. 任一侧为空 / 不同 OS 族 → False；
    2. 相等 → True；
    3. 根是文件系统根（POSIX ``posix:///``、Windows ``win32://c:/``）
       → 同族绝对身份直接 True，**不得**构造 ``root + "/"``；
    4. 其他根使用 ``root + "/"`` 边界，避免 ``/repo`` 匹配 ``/repos``。
    """
    if not identity or not root_identity:
        return False

    identity_is_win = identity.startswith("win32://")
    root_is_win = root_identity.startswith("win32://")
    if identity_is_win != root_is_win:
        return False

    if identity == root_identity:
        return True

    # POSIX 文件系统根：posix:/// 或 posix://
    if root_identity in ("posix:///", "posix://"):
        return identity.startswith("posix:///")

    # Windows 盘符根：win32://c:/ 或 win32://c:
    drive_root = re.fullmatch(r"win32://([a-z]):/?",
                              root_identity.casefold())
    if drive_root is not None:
        return identity.startswith(f"win32://{drive_root.group(1)}:/")

    # UNC 共享根：win32:////server/share
    root = root_identity.rstrip("/")
    return identity.startswith(root + "/")


# ---------------------------------------------------------------------------
# 新接口：身份上下文来源解析（M1a）
# ---------------------------------------------------------------------------
def _pick(source: object, key: str) -> Optional[str]:
    """从 dict 或对象中读取可选字段；缺失 / 空串统一返回 None。"""
    if source is None:
        return None
    if isinstance(source, dict):
        value = source.get(key)
    else:
        value = getattr(source, key, None)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def resolve_path_context(
    request_ctx: object = None,
    binding: object = None,
    task: object = None,
) -> PathContext | PathError:
    """按固定优先级解析一次请求的路径上下文。

    来源优先级（严格）：
    1. 本次请求（WS ``permit_request`` / ``lease_request``，REST body）；
    2. 会话绑定 ``session_bindings``；
    3. 任务登记 ``tasks``；
    4. 都没有 → ``E_PATH_CONTEXT_REQUIRED``，**不默认 posix**。

    ``workspace_root`` 取同一优先级，最后回退到任务的 ``work_dir``。
    三个调用点（裁决 / 授权写入 / 租约）必须共用本函数的结果，禁止各自
    读取字段或自行拼默认值。
    """
    os_values = [
        _pick(request_ctx, "client_os"),
        _pick(binding, "client_os"),
        _pick(task, "client_os"),
    ]
    declared_raw = next((value for value in os_values if value), None)
    if declared_raw is None:
        return PathError(
            E_PATH_CONTEXT_REQUIRED,
            "缺少客户端操作系统信息（client_os）；请在请求、会话绑定或任务登记中提供",
        )

    declared = normalize_os_family(declared_raw)
    if declared is None:
        return PathError(
            E_PATH_OS_MISMATCH,
            f"无法识别的 client_os：{declared_raw}",
        )

    workspace_root = (
        _pick(request_ctx, "workspace_root")
        or _pick(binding, "workspace_root")
        or _pick(task, "workspace_root")
        or _pick(task, "work_dir")
    )
    host = (
        _pick(request_ctx, "host")
        or _pick(binding, "host")
        or _pick(task, "host")
    )

    # 工作区根必须在任务根内（若两者都有）。
    task_root = _pick(task, "work_dir")
    if workspace_root and task_root and declared == "posix":
        try:
            root_norm = posixpath.normpath(task_root)
            ws_norm = posixpath.normpath(workspace_root)
        except (TypeError, ValueError):
            return PathError(E_PATH_UNRESOLVED, "工作区根无法解析")
        if not (ws_norm == root_norm or ws_norm.startswith(root_norm + "/")):
            return PathError(E_PATH_ESCAPE, "workspace_root 超出任务根范围")

    return PathContext(
        os_family=declared,
        workspace_root=workspace_root,
        host=host,
    )