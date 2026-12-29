"""A case names the refusal it expects.

``pytest.raises(Exception)`` passes on any error, a fault in the code included,
also with ``match=``. There is no list of exceptions: name the class, or for a
database rule the driver's class with the rule's name in ``match=``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
ANY_ERROR = frozenset({"Exception", "BaseException"})


def _is_any_error(said: ast.expr) -> bool:
    if isinstance(said, ast.Tuple):
        return any(_is_any_error(one) for one in said.elts)
    if isinstance(said, ast.Name):
        return said.id in ANY_ERROR
    # ``builtins.Exception``; ``pytest.fail.Exception`` is a class of its own
    return (
        isinstance(said, ast.Attribute)
        and said.attr in ANY_ERROR
        and isinstance(said.value, ast.Name)
        and said.value.id == "builtins"
    )


def any_error_lines(source: str) -> list[int]:
    """Where ``raises`` is told to take any error."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        called = node.func
        name = getattr(called, "attr", getattr(called, "id", ""))
        if name != "raises":
            continue
        said = [*node.args[:1]]
        said += [k.value for k in node.keywords if k.arg == "expected_exception"]
        if any(_is_any_error(one) for one in said):
            found.append(node.lineno)
    return sorted(found)


@pytest.mark.parametrize(
    "planted",
    [
        "with pytest.raises(Exception):\n    pass",
        "with pytest.raises(Exception, match='no'):\n    pass",
        "with raises(BaseException):\n    pass",
        "with pytest.raises((ValueError, Exception)):\n    pass",
        "pytest.raises(builtins.Exception, run)",
        "pytest.raises(expected_exception=Exception)",
    ],
)
def test_an_any_error_case_is_seen(planted: str) -> None:
    assert any_error_lines(planted) == [1]


def test_a_named_refusal_passes() -> None:
    named = (
        "pytest.raises((ValueError, KeyError))\n"
        "pytest.raises(pytest.fail.Exception)"
    )
    assert any_error_lines(named) == []


def test_no_case_takes_any_error() -> None:
    root = TESTS.parent
    folders = [TESTS, *sorted(root.glob("packages/*/tests"))]
    found = [
        f"{path.relative_to(root)}:{line}"
        for folder in folders
        for path in sorted(folder.rglob("*.py"))
        for line in any_error_lines(path.read_text())
    ]
    assert not found, "name the refusal these expect:\n" + "\n".join(found)
