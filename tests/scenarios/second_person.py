"""Finds, by reading the code, where an action refuses the person who made the
record (or whom it is about) without asking a second-person setting.

Two signs of such a refusal inside a `raise` or a returned sentence:

- the branch compares a maker (`..._by`, maker, claimant, employee) with the
  actor, or
- the sentence itself says so ("Somebody else ...", "Nobody decides ...").

It stands only when a second-person setting is behind it, in one of three ways
the code itself shows:

- the condition that leads there names the setting,
- what is compared with is a stored record's field that the module writes only
  where it asks the setting (a staged proposal), or
- it is one of the people who approved, the same condition says there are none
  without an approval request, and the module asks for none with the setting off.

Asking for a reason is not a refusal. What is written some other way is not
found by this.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"

_MAKER = re.compile(
    r"(created|requested|prepared|made|proposed|recorded|submitted|entered|drafted"
    r"|raised|opened|approved|decided|received|uploaded|started|captured|voided"
    r"|reversed|finalized|certified)_by|maker|preparer|requester|claimant"
    r"|employee_ref"
)
_ACTOR = re.compile(r"actor|_by\b|_by_id|principal|person_id|user_id|caller|approver")
_SENTENCE = re.compile(
    r"[Ss]omebody else (approves|decides|books|must|checks|releases|confirms|writes)"
    r"|[Aa]nother person|[Nn]obody (decides|approves)"
    r"|(by|require[ds]?) a different person"
    r"|(preparer|creator|requester) cannot (approve|decide)|own request"
    r"|approve (their|your) own|does not permit the requester"
    r"|forbids the batch creator|\bOWN_LEAVE\b"
)
_SETTING = re.compile(
    r"second|separat|four_eye|distinct|allow_own|allow_self|allow_repeat|maker_checker"
    r"|dual_control",
    re.I,
)


def _refuses(node: ast.stmt) -> str | None:
    """The text of a refusal: what is raised, or a sentence handed back."""
    if isinstance(node, ast.Raise) and node.exc is not None:
        text = ast.unparse(node.exc)
    elif isinstance(node, ast.Return) and isinstance(node.value, ast.Constant):
        text = str(node.value.value) if isinstance(node.value.value, str) else None
    else:
        return None
    return None if text is None or "ReasonRequired" in text else text


def _conditions(test: ast.expr) -> Iterator[list[ast.expr]]:
    """Each way the test can be true, as the parts that must all hold."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        for part in test.values:
            yield from _conditions(part)
    elif isinstance(test, ast.BoolOp):
        yield list(test.values)
    else:
        yield [test]


def _compares_maker(part: ast.expr, named: dict[str, ast.expr]) -> bool:
    if isinstance(part, ast.Name) and part.id in named:
        part = named[part.id]
    for node in ast.walk(part):
        if isinstance(node, ast.Compare) and isinstance(
            node.ops[0], ast.Eq | ast.Is | ast.In
        ):
            a, b = ast.unparse(node.left), ast.unparse(node.comparators[0])
            if (_MAKER.search(a) and _ACTOR.search(b)) or (
                _MAKER.search(b) and _ACTOR.search(a)
            ):
                return True
    return False


class _Module:
    """What one module shows about which of its records exist only behind a
    second-person setting."""

    def __init__(self, trees: list[ast.Module]) -> None:
        #: Field names of stored records written where the setting is asked.
        self.written_behind: set[str] = set()
        #: Whether it leaves before asking anybody when the setting is off.
        self.asks_none_when_off = False
        for tree in trees:
            for node in ast.walk(tree):
                if isinstance(node, ast.If):
                    test = ast.unparse(node.test)
                    if (
                        _SETTING.search(test)
                        and "== 'off'" in test
                        and any(
                            isinstance(s, ast.Return | ast.Raise) for s in node.body
                        )
                    ):
                        self.asks_none_when_off = True
                if isinstance(node, ast.FunctionDef) and any(
                    isinstance(n, ast.If) and _SETTING.search(ast.unparse(n.test))
                    for n in ast.walk(node)
                ):
                    self.written_behind |= {
                        key.value
                        for n in ast.walk(node)
                        if isinstance(n, ast.Dict)
                        for key in n.keys
                        if isinstance(key, ast.Constant) and isinstance(key.value, str)
                    }

    def behind(self, part: ast.expr, test: ast.expr) -> bool:
        if not isinstance(part, ast.Compare):
            return False
        for node in ast.walk(part):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in self.written_behind
            ):
                return True
        if not isinstance(part.ops[0], ast.In):
            return False
        people = ast.unparse(part.comparators[0])
        said = ast.unparse(test)
        return (
            self.asks_none_when_off
            and "request_id is None" in said
            and f"not {people}" in said
        )


def _walk(
    body: list[ast.stmt],
    above: list[ast.expr],
    named: dict[str, ast.expr],
    module: _Module,
) -> Iterator[tuple[int, str]]:
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield from _walk(node.body, [], {}, module)
            continue
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            named[node.targets[0].id] = node.value
        if isinstance(node, ast.If):
            said = [t for s in node.body if (t := _refuses(s)) is not None]
            if said:
                for parts in _conditions(node.test):
                    held = [*above, *parts]
                    by_maker = any(_compares_maker(p, named) for p in parts)
                    by_words = any(_SENTENCE.search(t) for t in said)
                    if (
                        (by_maker or by_words)
                        and not any(_SETTING.search(ast.unparse(p)) for p in held)
                        and not any(module.behind(p, node.test) for p in parts)
                    ):
                        yield node.lineno, ast.unparse(node.test)[:120]
                        break
            yield from _walk(node.body, [*above, node.test], named, module)
            yield from _walk(node.orelse, above, named, module)
            continue
        if (text := _refuses(node)) and not above and _SENTENCE.search(text):
            yield node.lineno, text[:120]
        for field in ("body", "orelse", "finalbody"):
            yield from _walk(getattr(node, field, []), above, named, module)
        for handler in getattr(node, "handlers", []):
            yield from _walk(handler.body, above, named, module)


def _sources() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(PACKAGES.glob("*/src/**/*.py")):
        if "migrations" not in path.parts:
            yield str(path.relative_to(PACKAGES)), ast.parse(path.read_text())


def refusals_of_the_maker() -> list[str]:
    sources = list(_sources())
    packages: dict[str, list[ast.Module]] = {}
    for name, tree in sources:
        packages.setdefault(name.split("/")[0], []).append(tree)
    modules = {package: _Module(trees) for package, trees in packages.items()}
    return [
        f"{name}:{line}: {said}"
        for name, tree in sources
        for line, said in _walk(tree.body, [], {}, modules[name.split("/")[0]])
    ]


def processes_that_start_refusing_their_own() -> list[str]:
    """An approval process or policy declared to refuse its own maker."""
    return [
        f"{name}:{node.lineno}: {node.arg}=False"
        for name, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.keyword)
        and node.arg in ("allow_own_approval", "allow_self_approval")
        and isinstance(node.value, ast.Constant)
        and node.value.value is False
    ]
