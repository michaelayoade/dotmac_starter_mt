"""A module's refusal says whether it speaks to a person (D-1356).

A module that has a ``Refused`` (its own error and a kernel refusal) is judged:

- outside ``contracts.py`` its bare own class is raised only for a fault in the
  code, with a message that starts ``fault: ``;
- no refusal holds ``!r``, or the text of a Python error it caught.

A module without one is printed as not judged, never as right. There is no list
of exceptions.
"""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
SAID = frozenset({"ConflictError", "BadRequestError"})
PYTHON_ERRORS = frozenset(
    name
    for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, BaseException)
)
FAULT = "fault: "


def _name(node: ast.expr) -> str:
    return getattr(node, "attr", getattr(node, "id", ""))


def refusal_classes(trees: list[ast.Module]) -> tuple[set[str], set[str]]:
    """The module's ``Refused...`` classes, and the own classes under them."""
    said: set[str] = set()
    own: set[str] = set()
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = {_name(base) for base in node.bases}
            if node.name.startswith("Refused") and bases & SAID:
                said.add(node.name)
                own |= bases - SAID
    return said, own


def _starts_as_fault(call: ast.expr | None) -> bool:
    if not isinstance(call, ast.Call) or not call.args:
        return False
    first = call.args[0]
    if isinstance(first, ast.JoinedStr) and first.values:
        first = first.values[0]
    return isinstance(first, ast.Constant) and str(first.value).startswith(FAULT)


def wrong_order(tree: ast.Module) -> list[int]:
    """A ``Refused...`` whose kernel refusal is not its first base: a Python
    error before it takes over ``__init__``, so ``code`` and ``refusal`` are never
    set and the answer by API is a fault."""
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and node.name.startswith("Refused")
        and {_name(base) for base in node.bases} & SAID
        and _name(node.bases[0]) not in SAID
    )


def bare_raises(tree: ast.Module, own: set[str]) -> list[int]:
    """Where an own class is raised with words that could reach a person."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if _name(raised) in own and not _starts_as_fault(node.exc):
            found.append(node.lineno)
    return sorted(found)


def _caught_python_errors(tree: ast.Module) -> list[tuple[ast.ExceptHandler, str]]:
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler) or not node.name:
            continue
        kinds = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
        if any(kind is not None and _name(kind) in PYTHON_ERRORS for kind in kinds):
            found.append((node, node.name))
    return found


def _shows(call: ast.Call, caught: str | None) -> bool:
    for part in ast.walk(call):
        if isinstance(part, ast.FormattedValue):
            if part.conversion == ord("r") or _name(part.value) == caught:
                return True
        if (
            isinstance(part, ast.Call)
            and _name(part.func) in ("str", "repr")
            and part.args
            and caught is not None
            and _name(part.args[0]) == caught
        ):
            return True
    return False


def technical_texts(tree: ast.Module, said: set[str]) -> list[int]:
    """Where a refusal for a person is built from program text."""
    speaking = said | SAID

    def refusals(node: ast.AST) -> list[ast.Call]:
        return [
            item
            for item in ast.walk(node)
            if isinstance(item, ast.Call) and _name(item.func) in speaking
        ]

    found = {call.lineno for call in refusals(tree) if _shows(call, None)}
    for handler, caught in _caught_python_errors(tree):
        found |= {call.lineno for call in refusals(handler) if _shows(call, caught)}
    return sorted(found)


@pytest.mark.parametrize(
    "planted",
    [
        "raise Own('a sentence')",
        "raise Own(f'{name} is wrong')",
        "raise Own",
        "raise service.Own(message)",
    ],
)
def test_a_bare_own_class_is_seen(planted: str) -> None:
    assert bare_raises(ast.parse(planted), {"Own"}) == [1]


def test_a_fault_in_the_code_passes() -> None:
    fault = "raise Own('fault: no rows')\nraise Own(f'fault: {name}')"
    assert bare_raises(ast.parse(fault), {"Own"}) == []


def test_the_kernel_refusal_comes_first() -> None:
    assert wrong_order(ast.parse("class Refused(Own, ConflictError): pass")) == [1]
    assert wrong_order(ast.parse("class Refused(ConflictError, Own): pass")) == []


@pytest.mark.parametrize(
    "planted",
    [
        "raise Refused(f'{value!r} is not known')",
        "try:\n    pass\nexcept ValueError as e:\n    raise ConflictError(str(e))",
        "try:\n    pass\nexcept (Own, KeyError) as e:\n    raise Refused(f'no: {e}')",
    ],
)
def test_program_text_is_seen(planted: str) -> None:
    assert len(technical_texts(ast.parse(planted), {"Refused"})) == 1


def test_no_refusal_speaks_in_program_text() -> None:
    wrong: list[str] = []
    not_judged: list[str] = []
    for package in sorted(PACKAGES.glob("*/src/*")):
        files = sorted(package.rglob("*.py"))
        trees = {path: ast.parse(path.read_text()) for path in files}
        said, own = refusal_classes(list(trees.values()))
        if not said:
            not_judged.append(package.name)
            continue
        for path, tree in trees.items():
            where = path.relative_to(PACKAGES)
            wrong += [f"{where}:{line} base order" for line in wrong_order(tree)]
            if path.name != "contracts.py":
                wrong += [f"{where}:{line} bare" for line in bare_raises(tree, own)]
            wrong += [
                f"{where}:{line} program text" for line in technical_texts(tree, said)
            ]
    print("not judged: " + ", ".join(not_judged))
    assert not wrong, "\n".join(wrong)
