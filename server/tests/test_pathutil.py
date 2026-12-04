"""路径归一化与越界检测单元测试。"""
from app.pathutil import is_escape, normalize_path


def test_normalize_collapses_dot_dot():
    assert normalize_path("/a/./b/../c") == "/a/c"


def test_normalize_unifies_separators():
    assert normalize_path("a\\b\\..\\c") == "a/c"


def test_normalize_keeps_leading_dotdot():
    assert normalize_path("../../etc/passwd") == "../../etc/passwd"


def test_normalize_empty_is_dot():
    assert normalize_path("") == "."
    assert normalize_path(".") == "."
    assert normalize_path("./") == "."


def test_normalize_strips_trailing_slash():
    assert normalize_path("/a/b/") == "/a/b"


def test_is_escape_relative_traversal():
    assert is_escape(normalize_path("../../etc"), "/repo") is True


def test_is_escape_absolute_inside_root():
    assert is_escape(normalize_path("/repo/src/a.py"), "/repo") is False


def test_is_escape_root_boundary_strict():
    assert is_escape(normalize_path("/repos"), "/repo") is True


def test_is_escape_none_root_only_leading():
    assert is_escape("../../etc", None) is True
    assert is_escape("/etc/passwd", None) is False