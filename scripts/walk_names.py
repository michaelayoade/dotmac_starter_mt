"""Every fixed name a walk or a helper of it gives, looked up in the declarations.

    python scripts/walk_names.py [--unread] [--out FILE]

A walk that names a kind of record, an action, a line of a form, a page, a
right, a setting, a job, a task, an event, a capability, a connection point or
a standard role that is not there stops at that step, however far off the walk
itself the name is written (D-2039). The names are read from the text of each
test and everything it reaches: helpers through imports, fixtures, and the
methods of a class that are named. They are looked up in the composed example
application. No test and no helper is run or imported, and no database is used.

A name a run builds is counted as not looked at. The name ``job_run`` takes is
only a label in the history, so it is not looked up. ``walk_presses.py`` judges
what each press is given (fields, choices, a role's rights); this one only says
whether the names exist, for every line a walk can reach.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import journey_register  # noqa: E402

_VERSIONED = re.compile(r"[a-z][a-z_]*(\.[a-z_]+)+\.v\d+")
_SCENARIOS = "tests.scenarios"


@dataclass
class Declared:
    """What the application declares, by kind of name."""

    #: record kind (a resource) -> its actions, and the kinds of its lines
    actions: dict[str, set[str]] = field(default_factory=dict)
    lines: dict[str, set[str]] = field(default_factory=dict)
    #: every declared kind, with or without a resource
    kinds: set[str] = field(default_factory=set)
    #: page name -> the record actions a portal can press there
    pages: dict[str, set[str]] = field(default_factory=dict)
    rights: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)
    settings: set[tuple[str, str]] = field(default_factory=set)
    jobs: set[str] = field(default_factory=set)  # "module.code"
    tasks: set[str] = field(default_factory=set)  # "module:code"
    events: set[str] = field(default_factory=set)
    capabilities: set[str] = field(default_factory=set)
    points: set[str] = field(default_factory=set)
    #: a product name by module and attribute; ``None`` where it isn't there
    load: Callable[[str, str], Any] = lambda module, name: None
    #: the actions of the record a model holds; ``None`` where it can't be said
    of_model: Callable[[Any], set[str] | None] = lambda model: None


@dataclass
class Report:
    #: scenario id -> the names it reaches that aren't there
    findings: dict[str, list[str]] = field(default_factory=dict)
    #: (place, kind of name, name) looked up, and (place, kind) not looked at
    looked: set[tuple[str, str, str]] = field(default_factory=set)
    not_looked: set[tuple[str, str]] = field(default_factory=set)
    #: name not there -> the places that give it
    places: dict[str, set[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Ref:
    """A record kind a walk holds (``kind("x")``), or its list's description."""

    what: str  # "kind" or "spec"
    code: str


@dataclass(frozen=True)
class _ModuleRef:
    name: str


class _Source(journey_register._Module):
    def __init__(self, root: Path, path: Path) -> None:
        super().__init__(root, path)
        self.dotted = self.path.removesuffix(".py").replace("/", ".")
        #: every imported name -> (module, name there); ``""``: the module
        self.all: dict[str, tuple[str, str]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    self.all[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.all[alias.asname] = (alias.name, "")
        # ``DESK, PLANNER = ("desk", "agent"), ("planner", "planner")``
        for node in self.tree.body:
            if not isinstance(node, ast.Assign) or not isinstance(
                node.value, ast.Tuple
            ):
                continue
            for target in node.targets:
                if not isinstance(target, ast.Tuple):
                    continue
                for one, value in zip(target.elts, node.value.elts, strict=False):
                    if isinstance(one, ast.Name):
                        made = ast.Assign(targets=[one], value=value)
                        self.names[one.id] = ast.copy_location(made, node)


def _fixture(node: ast.AST) -> ast.Call | ast.expr | None:
    if isinstance(node, ast.FunctionDef):
        for said in node.decorator_list:
            if "fixture" in ast.unparse(said):
                return said
    return None


class _Code:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.read: dict[str, _Source | None] = {}

    def source(self, dotted: str) -> _Source | None:
        if dotted not in self.read:
            path = self.root / (dotted.replace(".", "/") + ".py")
            self.read[dotted] = _Source(self.root, path) if path.is_file() else None
        return self.read[dotted]

    def find(self, held: _Source, name: str) -> tuple[_Source, ast.AST] | None:
        """The module-level statement of ``tests`` that a name stands for."""
        for _ in range(8):
            if name in held.names:
                return held, held.names[name]
            where, there = held.all.get(name, ("", ""))
            if not where.startswith("tests") or not there:
                return None
            other = self.source(where)
            if other is None:
                return None
            held, name = other, there
        return None

    def reach(
        self, start: _Source, test: ast.FunctionDef, case: str = ""
    ) -> list[tuple[_Source, ast.AST]]:
        """The test, its fixtures and every statement of ``tests`` they name,
        and those name. A class counts with the methods that are named."""
        out: list[tuple[_Source, ast.AST]] = []
        seen: set[int] = set()
        waiting: list[tuple[_Source, ast.AST]] = [(start, test)]
        classes: list[tuple[_Source, ast.ClassDef]] = []
        attributes: set[str] = set()
        conftest = self.source(f"{_SCENARIOS}.conftest")
        for module in (start, conftest):
            for node in module.tree.body if module else ():
                said = _fixture(node)
                if said is not None and "autouse=True" in ast.unparse(said):
                    waiting.append((module, node))  # type: ignore[arg-type]
        while waiting:
            while waiting:
                held, node = waiting.pop()
                if id(node) in seen:
                    continue
                seen.add(id(node))
                if isinstance(node, ast.ClassDef):
                    classes.append((held, node))
                    parts: list[ast.AST] = [
                        *node.bases,
                        *node.decorator_list,
                        *(s for s in node.body if not isinstance(s, ast.FunctionDef)),
                    ]
                    node = ast.Module(body=parts, type_ignores=[])  # type: ignore[arg-type]
                if (
                    case
                    and isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Dict)
                ):
                    for key, value in zip(
                        node.value.keys, node.value.values, strict=True
                    ):
                        if isinstance(key, ast.Constant) and key.value == case:
                            node = value
                out.append((held, node))
                waiting += self._asked(held, node, conftest)
                for item in ast.walk(node):
                    if isinstance(item, ast.Name):
                        if found := self.find(held, item.id):
                            waiting.append(found)
                    elif isinstance(item, ast.Attribute):
                        attributes.add(item.attr)
                        if isinstance(item.value, ast.Name):
                            where, there = held.all.get(item.value.id, ("", ""))
                            dotted = f"{where}.{there}" if there else where
                            if dotted.startswith("tests") and (
                                other := self.source(dotted)
                            ):
                                if item.attr in other.names:
                                    waiting.append((other, other.names[item.attr]))
            for held, made in classes:
                waiting += [
                    (held, s)
                    for s in made.body
                    if isinstance(s, ast.FunctionDef)
                    and id(s) not in seen
                    and (s.name in attributes or s.name.startswith("__"))
                ]
        return out

    def _asked(
        self, held: _Source, node: ast.AST, conftest: _Source | None
    ) -> Iterator[tuple[_Source, ast.AST]]:
        """The fixtures a test or a fixture asks for."""
        if not isinstance(node, ast.FunctionDef):
            return
        if not (node.name.startswith("test_") or _fixture(node) is not None):
            return
        names = [a.arg for a in (*node.args.args, *node.args.kwonlyargs)]
        for said in node.decorator_list:
            if isinstance(said, ast.Call) and ast.unparse(said.func).endswith(
                "usefixtures"
            ):
                names += [a.value for a in said.args if isinstance(a, ast.Constant)]  # type: ignore[misc]
        for name in names:
            found = self.find(held, name)
            if found is None and conftest is not None:
                found = self.find(conftest, name)
            if found is None:
                continue
            where, made = found
            if isinstance(made, ast.Assign) and isinstance(made.value, ast.Name):
                aliased = self.find(where, made.value.id)
                if aliased is not None:
                    yield aliased
            elif _fixture(made) is not None:
                yield found


def _bindings(node: ast.AST) -> dict[str, list[tuple[ast.expr, int | None] | None]]:
    """What each local name of a statement is made from. ``None``: from
    something that can't be read."""
    held: dict[str, list[tuple[ast.expr, int | None] | None]] = {}
    plain: set[int] = set()

    def bind(target: ast.AST, made: tuple[ast.expr, int | None] | None) -> None:
        if isinstance(target, ast.Name):
            plain.add(id(target))
            held.setdefault(target.id, []).append(made)

    def each(target: ast.AST, over: ast.expr) -> None:
        if isinstance(target, ast.Tuple):
            for at, one in enumerate(target.elts):
                bind(one, (over, at))
        else:
            bind(target, (over, -1))

    for item in ast.walk(node):
        if isinstance(item, ast.Assign):
            for target in item.targets:
                bind(target, (item.value, None))
        elif isinstance(item, ast.AnnAssign) and item.value is not None:
            bind(item.target, (item.value, None))
        elif isinstance(item, ast.For | ast.comprehension):
            each(item.target, item.iter)
    for item in ast.walk(node):
        if isinstance(item, ast.arg):
            held.setdefault(item.arg, []).append(None)
        elif (
            isinstance(item, ast.Name)
            and isinstance(item.ctx, ast.Store)
            and id(item) not in plain
        ):
            held.setdefault(item.id, []).append(None)
    return held


class _Reader:
    """The names one statement gives."""

    def __init__(
        self,
        code: _Code,
        declared: Declared,
        held: _Source,
        node: ast.AST,
    ) -> None:
        self.code, self.declared, self.held, self.node = code, declared, held, node
        self.local = {} if isinstance(node, ast.Assign) else _bindings(node)
        self.said: list[tuple[int, str, str | None, str]] = []

    # -- what an expression stands for -------------------------------------
    def values(
        self, expr: ast.AST, held: _Source | None = None, seen: frozenset = frozenset()
    ) -> list[Any] | None:
        """Every value ``expr`` can be, or ``None`` where only a run knows."""
        here = held or self.held
        if isinstance(expr, ast.Constant):
            return [expr.value]
        if isinstance(expr, ast.Name):
            return self._name(expr.id, here, held is None, seen)
        if isinstance(expr, ast.Tuple | ast.List | ast.Set):
            out: list[Any] = []
            for one in expr.elts:
                got = self.values(one, held, seen)
                if got is None or len(got) != 1:
                    return None
                if isinstance(one, ast.Starred):
                    out += list(got[0])
                else:
                    out.append(got[0])
            return [tuple(out)]
        if isinstance(expr, ast.Starred):
            return self.values(expr.value, held, seen)
        if isinstance(expr, ast.Attribute):
            got = self.values(expr.value, held, seen)
            if got is None:
                return None
            found = [self._attribute(one, expr.attr, seen) for one in got]
            if any(one is None for one in found):
                return None
            return [x for one in found for x in one]  # type: ignore[union-attr]
        if isinstance(expr, ast.Call):
            name = ast.unparse(expr.func).rpartition(".")[2]
            if name in ("kind", "SettingDomain") and len(expr.args) == 1:
                got = self.values(expr.args[0], held, seen)
                if got is None:
                    return None
                return [_Ref("kind", v) for v in got] if name == "kind" else got
            if name in ("frozenset", "set", "tuple", "list") and len(expr.args) == 1:
                return self.values(expr.args[0], held, seen)
        return None

    def _name(
        self, name: str, held: _Source, local: bool, seen: frozenset
    ) -> list[Any] | None:
        mark = (held.dotted, name, local)
        if mark in seen:
            return None
        seen = seen | {mark}
        if local and name in self.local:
            out: list[Any] = []
            if len(self.local[name]) > 1 and any(
                m and m[1] is not None for m in self.local[name]
            ):
                return None
            for made in self.local[name]:
                if made is None:
                    return None
                expr, at = made
                if (
                    at is not None
                    and at >= 0
                    and len(self.local[name]) == 1
                    and isinstance(expr, ast.Tuple | ast.List)
                    and all(isinstance(row, ast.Tuple) for row in expr.elts)
                    and all(at < len(row.elts) for row in expr.elts)
                ):
                    column = [
                        self.values(row.elts[at], None, seen) for row in expr.elts
                    ]
                    if any(one is None or len(one) != 1 for one in column):
                        return None
                    return [one[0] for one in column if one is not None]
                got = self.values(expr, None, seen)
                if got is None:
                    return None
                if at is None:
                    out += got
                    continue
                for over in got:
                    if not isinstance(over, tuple):
                        return None
                    for one in over:
                        if at < 0:
                            out.append(one)
                        elif isinstance(one, tuple) and at < len(one):
                            out.append(one[at])
                        else:
                            return None
            return out
        if name in held.names:
            node = held.names[name]
            if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
                return self.values(node.value, held, seen)
            return None
        where, there = held.all.get(name, ("", ""))
        if not where:
            return None
        if not there:
            return [_ModuleRef(where)]
        if where.startswith("tests"):
            other = self.code.source(where)
            if other is None:
                return None
            if there in other.names or there in other.all:
                return self._name(there, other, False, seen)
            return (
                [_ModuleRef(f"{where}.{there}")]
                if (self.code.source(f"{where}.{there}"))
                else None
            )
        found = self.declared.load(where, there)
        return None if found is None else [found]

    def _attribute(self, held: Any, attr: str, seen: frozenset) -> list[Any] | None:
        if isinstance(held, _ModuleRef):
            if held.name.startswith("tests"):
                other = self.code.source(held.name)
                if other is None:
                    return None
                return self._name(attr, other, False, seen)
            found = self.declared.load(held.name, attr)
            return None if found is None else [found]
        if isinstance(held, _Ref):
            if held.what == "kind" and attr == "kind":
                return [held]
            if held.what == "kind" and attr == "declared":
                return [held]
            if attr == "spec":
                return [_Ref("spec", held.code)]
            return None
        if isinstance(held, str | tuple):
            return None
        found = getattr(held, attr, None)
        return None if found is None else [found]

    def strings(
        self, expr: ast.AST, held: _Source | None = None, seen: frozenset = frozenset()
    ) -> tuple[set[str], bool]:
        """The strings in a collection, and whether that is all of them."""
        if isinstance(expr, ast.Set | ast.Tuple | ast.List):
            parts: list[ast.expr] = list(expr.elts)
        elif isinstance(expr, ast.Starred):
            parts = [expr.value]
        elif isinstance(expr, ast.BinOp):
            parts = [expr.left, expr.right]
        elif isinstance(expr, ast.Call) and ast.unparse(expr.func).rpartition(".")[
            2
        ] in ("of", "frozenset", "set", "tuple", "list", "sorted", "union"):
            parts = list(expr.args)
            if isinstance(expr.func, ast.Attribute) and expr.func.attr == "union":
                parts.append(expr.func.value)
        elif held is None and isinstance(expr, ast.Name) and expr.id in self.local:
            given = self.local[expr.id]
            if (mark := ("", expr.id)) in seen or not all(
                one is not None and one[1] is None for one in given
            ):
                got = self.values(expr)
                fixed = got is not None and all(isinstance(v, str) for v in got)
                return (set(got), True) if fixed else (set(), False)
            seen = seen | {mark}
            parts = [one[0] for one in given if one is not None]
        elif (made := self._constant(expr, held or self.held)) is not None:
            if (mark := (made[0].dotted, id(made[1]))) in seen:
                return set(), False
            return self.strings(made[1], made[0], seen | {mark})
        else:
            got = self.values(expr, held)
            if got is None:
                return set(), False
            said: set[str] = set()
            whole = True
            for one in got:
                if isinstance(one, str):
                    said.add(one)
                elif isinstance(one, tuple | list | set | frozenset):
                    said |= {x for x in one if isinstance(x, str)}
                    whole = whole and all(isinstance(x, str) for x in one)
                else:
                    whole = False
            return said, whole
        out: set[str] = set()
        whole = True
        for one in parts:
            said, all_of = self.strings(one, held, seen)
            out |= said
            whole = whole and all_of
        return out, whole

    def _constant(
        self, expr: ast.AST, held: _Source
    ) -> tuple[_Source, ast.expr] | None:
        """The statement of ``tests`` that makes a module-level name."""
        name, where = "", held
        if isinstance(expr, ast.Name):
            if held is not self.held or expr.id not in self.local:
                name = expr.id
        elif isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            module, there = held.all.get(expr.value.id, ("", ""))
            dotted = f"{module}.{there}" if there else module
            if dotted.startswith("tests") and (other := self.code.source(dotted)):
                name, where = expr.attr, other
        found = self.code.find(where, name) if name else None
        if found is None or not isinstance(found[1], ast.Assign | ast.AnnAssign):
            return None
        return None if found[1].value is None else (found[0], found[1].value)

    # -- the lookups --------------------------------------------------------
    def say(self, line: int, what: str, name: str | None, wrong: str = "") -> None:
        """``name`` None: not looked at. ``wrong`` empty: it is there."""
        self.said.append((line, what, name, wrong))

    def names(self, expr: ast.AST | None, what: str) -> list[str] | None:
        """The fixed names an argument gives; counted where it has none."""
        if expr is None:
            return None
        got = self.values(expr)
        if got is None or not all(isinstance(v, str) for v in got):
            self.say(expr.lineno, what, None)  # type: ignore[attr-defined]
            return None
        return got

    def look(self, expr: ast.AST | None, what: str, there: Any) -> list[str]:
        got = self.names(expr, what) or []
        for one in got:
            wrong = "" if one in there else f"no {what} {one}"
            self.say(expr.lineno, what, one, wrong)  # type: ignore[union-attr]
        return got

    def action(
        self, expr: ast.AST | None, owners: list[tuple[str, set[str]]] | None
    ) -> None:
        """``owners``: each record it may be pressed on, with its actions. Where
        the record is only known at a run, a name no record has is still not
        there."""
        for one in self.names(expr, "action") or []:
            line = expr.lineno  # type: ignore[union-attr]
            if owners is None:
                anywhere = set().union(
                    *self.declared.actions.values(), *self.declared.pages.values()
                )
                if one in anywhere:
                    self.say(line, "action", None)
                else:
                    self.say(line, "action", one, f"no action {one} on any record")
                continue
            for owner, has in owners:
                wrong = "" if one in has else f"no action {owner}.{one}"
                self.say(line, "action", one, wrong)

    def rights(self, expr: ast.AST) -> None:
        said, whole = self.strings(expr)
        if not whole:
            self.say(expr.lineno, "right", None)  # type: ignore[attr-defined]
        for one in sorted(said):
            wrong = "" if one in self.declared.rights else f"no right {one}"
            self.say(expr.lineno, "right", one, wrong)  # type: ignore[attr-defined]

    def origin(self, func: ast.expr) -> tuple[str, str]:
        """Where the called name is from: (module, name)."""
        if isinstance(func, ast.Name):
            if func.id in self.held.all and func.id not in self.held.names:
                return self.held.all[func.id]
            return self.held.dotted, func.id
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and func.value.id in self.held.all:
                where, there = self.held.all[func.value.id]
                return (f"{where}.{there}" if there else where), func.attr
            return "", func.attr
        return "", ""

    def call(self, n: ast.Call) -> None:
        where, name = self.origin(n.func)
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        starred = any(isinstance(a, ast.Starred) for a in n.args)

        def at(index: int, word: str = "") -> ast.expr | None:
            if word in kw:
                return kw[word]
            if starred or index >= len(n.args):
                return None
            return n.args[index]

        short = where.rpartition(".")[2]
        ours = f"{short}.{name}"
        declared = self.declared
        if ours in ("journey.make", "journey.act"):
            codes = self.look(at(4, "code"), "record kind", declared.actions)
            if name == "act":
                self.action(at(5, "action"), self._records(codes))
            elif isinstance(lines := kw.get("lines"), ast.Dict):
                for key in lines.keys:
                    for one in self.names(key, "form line") or []:
                        for code in codes:
                            if code in declared.actions:
                                wrong = (
                                    ""
                                    if one in declared.lines.get(code, ())
                                    else f"no form line {code}.{one}"
                                )
                                self.say(key.lineno, "form line", one, wrong)  # type: ignore[union-attr]
        elif ours == "journey.kind" or ours == "samples.resource_of_kind":
            self.look(at(0, "code"), "record kind", declared.actions)
        elif ours == "journey.asked_in_new" or (
            short == "people" and name in ("seen", "sees", "pressable")
        ):
            self.look(at(1, "code"), "record kind", declared.actions)
        elif ours == "doctype.kind_named":
            self.look(at(0, "code"), "declared kind", declared.kinds)
        elif ours == "samples.resource_named":
            self.look(at(0, "code"), "page", declared.pages)
        elif ours in ("journey.carry_out", "record_actions.carry_out"):
            self.action(at(2, "action"), self._model(at(1, "model")))
        elif ours == "list_action.run_action":
            self.action(at(2, "action"), self._spec(at(1, "spec")))
        elif ours == "doctype_resource.send":
            self.action(at(2, "action"), self._spec(at(1, "item")))
        elif short == "portal_person" and name in ("press", "press_with_file"):
            pages = self.look(at(1, "code"), "page", declared.pages)
            self.action(
                at(3, "action"),
                [(p, declared.pages[p]) for p in pages if p in declared.pages] or None,
            )
        elif name == "Step":
            if "kinds" in kw:
                said, _ = self.strings(kw["kinds"])
                for one in sorted(said):
                    wrong = "" if one in declared.actions else f"no record kind {one}"
                    self.say(n.lineno, "record kind", one, wrong)
        elif isinstance(n.func, ast.Attribute):
            self.method(n, name, at)
        if short == "queued" and name in ("run_queued", "queues_a_run"):
            self.look(at(1, "task"), "task", declared.tasks)
        elif name == "upsert_by_key" or name == "resolve_value":
            self.setting(n, at(1, "domain"), at(2, "key"))
        elif name in ("active_contributions", "by_code"):
            self.look(at(0, "point"), "connection point", declared.points)
        elif name == "of" and short == "roles":
            for one in n.args:
                self.rights(one)
        if "rights" in kw:
            self.rights(kw["rights"])

    def method(self, n: ast.Call, name: str, at: Any) -> None:
        declared = self.declared
        if name == "hired" and len(n.args) == 2:
            self.look(at(1, "role"), "standard role", declared.roles)
        elif name == "acting":
            given: list[ast.expr] = list(n.args)
            if len(given) == 1 and isinstance(given[0], ast.Starred):
                got = self.values(given[0])
                if got is None or not all(isinstance(v, tuple) for v in got):
                    self.say(n.lineno, "standard role", None)
                    return
                for pair in got:
                    if len(pair) == 2:
                        role = ast.Constant(pair[1], lineno=n.lineno)
                        self.look(role, "standard role", declared.roles)
            elif len(given) == 2:
                self.look(given[1], "standard role", declared.roles)
        elif name == "staff" and (rights := at(1, "rights")) is not None:
            self.rights(rights)
        elif name == "can" and len(n.args) == 1:
            self.look(n.args[0], "right", declared.rights)
        elif name == "run_job":
            module = self.names(at(0, "module"), "job")
            code = self.names(at(1, "code"), "job")
            if len(n.args) > 2 or any(k.arg == "jobs" for k in n.keywords):
                self.say(n.lineno, "job", None)  # a link's own list of jobs
            elif module and code:
                for one in (f"{m}.{c}" for m in module for c in code):
                    wrong = "" if one in declared.jobs else f"no job {one}"
                    self.say(n.lineno, "job", one, wrong)

    def setting(
        self, n: ast.Call, domain: ast.expr | None, key: ast.expr | None
    ) -> None:
        if domain is None or key is None:
            return
        domains, keys = self.values(domain), self.values(key)
        if domains is None or keys is None:
            self.say(n.lineno, "setting", None)
            return
        # both from one loop: they go in pairs, in its order
        if len(domains) == 1:
            domains = domains * len(keys)
        if len(keys) == 1:
            keys = keys * len(domains)
        if len(domains) != len(keys):
            self.say(n.lineno, "setting", None)
            return
        for area, one in zip(domains, keys, strict=True):
            area = getattr(area, "value", area)
            word = f"{area}.{one}"
            wrong = "" if (area, one) in self.declared.settings else "no setting "
            self.say(n.lineno, "setting", word, wrong and wrong + word)

    def _records(self, codes: list[str]) -> list[tuple[str, set[str]]] | None:
        if not codes:
            return None
        has = self.declared.actions
        return [(c, has[c]) for c in codes if c in has]

    def _model(self, expr: ast.expr | None) -> list[tuple[str, set[str]]] | None:
        got = None if expr is None else self.values(expr)
        if got is None:
            return None
        found = [(m, self.declared.of_model(m)) for m in got]
        if any(has is None for _, has in found):
            return None
        return [(getattr(m, "__name__", str(m)), has) for m, has in found]  # type: ignore[misc]

    def _spec(self, expr: ast.expr | None) -> list[tuple[str, set[str]]] | None:
        got = None if expr is None else self.values(expr)
        if got is None:
            return None
        out: list[tuple[str, set[str]]] = []
        for one in got:
            if isinstance(one, _Ref):
                if one.code in self.declared.actions:
                    out.append((one.code, self.declared.actions[one.code]))
                continue
            listed = getattr(one, "actions", None)
            if listed is None:
                return None
            out.append((getattr(one, "code", "list"), {a.code for a in listed}))
        return out

    def read(self) -> list[tuple[int, str, str | None, str]]:
        declared = self.declared
        for item in ast.walk(self.node):
            if isinstance(item, ast.Call):
                self.call(item)
            elif (
                isinstance(item, ast.Constant)
                and isinstance(item.value, str)
                and _VERSIONED.fullmatch(item.value)
            ):
                known = item.value in declared.events | declared.capabilities
                wrong = "" if known else f"no event or capability {item.value}"
                self.say(item.lineno, "event or capability", item.value, wrong)
        # the walks' people hold what roles.py lists
        node = self.node
        if (
            self.held.dotted == f"{_SCENARIOS}.roles"
            and isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Tuple | ast.Set | ast.Call | ast.BinOp)
        ):
            self.rights(node.value)
        return self.said


def read(root: Path, declared: Declared) -> Report:
    """Every scenario of the tree, by the ids the journeys page gives them."""
    code = _Code(root)
    report = Report()
    done: dict[tuple[str, int], list[tuple[int, str, str | None, str]]] = {}
    walks = set((root / journey_register.SCENARIOS).glob("test_*.py"))
    walks |= {root / s.path for s in journey_register.scenarios(root)[0]}
    for path in sorted(walks):
        dotted = path.relative_to(root).with_suffix("").as_posix().replace("/", ".")
        module = code.source(dotted)
        assert module is not None
        for test in module.tree.body:
            if not (
                isinstance(test, ast.FunctionDef) and test.name.startswith("test_")
            ):
                continue
            name = f"{module.path}::{test.name}"
            cases = [(name, "")] + [
                (f"{name}[{case}]", case) for case, _ in journey_register._cases(test)
            ]
            for ident, case in cases:
                wrong_here: dict[str, None] = {}
                for held, node in code.reach(module, test, case):
                    key = (held.path, id(node))
                    # a class without its methods is made anew each time
                    if isinstance(node, ast.Module) or key not in done:
                        said = _Reader(code, declared, held, node).read()
                        if not isinstance(node, ast.Module):
                            done[key] = said
                    else:
                        said = done[key]
                    for line, what, one, wrong in said:
                        place = f"{held.path}:{line}"
                        if one is None:
                            report.not_looked.add((place, what))
                            continue
                        report.looked.add((place, what, one))
                        if wrong:
                            wrong_here[wrong] = None
                            report.places.setdefault(wrong, set()).add(place)
                if wrong_here:
                    report.findings[ident] = sorted(wrong_here)
    return report


def declared_by_the_app() -> Declared:
    """The composed example application: declarations only, no database."""
    from scripts import walk_presses

    walk_presses.compose_app()
    from dotmac_integration.capability_registry import capability_registry
    from dotmac_kernel import doctype
    from dotmac_kernel.doctype_resource import all_resources, loaded_kinds
    from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
    from dotmac_kernel.outside_switches import customer_switches
    from dotmac_kernel.permissions import STAFF_ROLE, SUPER_ROLE, active_permissions
    from dotmac_kernel.settings_resolver import all_specs
    from dotmac_staff_workspace.packs import standard_pack

    from app.example.assembly import assembly

    def codes(rows: Any) -> set[str]:
        return {r if isinstance(r, str) else r.code for r in rows}

    def of_model(model: Any) -> set[str] | None:
        table = getattr(model, "__table__", None)
        kind = None if table is None else doctype.kind_of(table)
        if kind is None:
            return None
        has = codes(kind.lifecycle.actions) | codes(kind.record_actions)
        return has | out.actions.get(kind.code, set())

    def load(module: str, name: str) -> Any:
        if not module.startswith(("dotmac_", "app.")):
            return None
        try:
            found = importlib.import_module(module)
            if not hasattr(found, name):
                return importlib.import_module(f"{module}.{name}")
            return getattr(found, name)
        except ImportError:
            return None

    out = Declared(load=load, of_model=of_model)
    for item in all_resources():
        kind = item.model.__kind__
        spec = item.kind.declared.spec
        own = codes(spec.actions) | codes(kind.record_actions)
        out.pages[item.code] = out.pages[kind.code] = codes(kind.record_actions)
        out.actions[kind.code] = own
        out.lines[kind.code] = {line.model.__kind__.code for line in item.lines}
    for kind_code, item in list(out.actions.items()):
        found = doctype.kind_named(kind_code)
        if found is not None:
            item |= codes(found[0].lifecycle.actions)
    out.kinds = set(doctype._KINDS)
    out.rights = set(active_permissions().codes())
    out.roles = {STAFF_ROLE, SUPER_ROLE} | {r.slug for r in standard_pack().roles}
    # the switches of what customers may do are registered when first asked
    customer_switches(tuple(loaded_kinds()))
    out.settings = {(getattr(s.domain, "value", s.domain), s.key) for s in all_specs()}
    listed = [
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in assembly.modules
    ]
    for module in ModuleRegistry._with_links(listed):
        out.jobs |= {f"{module.code}.{j.code}" for j in module.jobs}
        out.tasks |= {f"{module.code}:{t.code}" for t in module.tasks}
        out.events |= set(module.outbox_event_types)
        out.points |= {p.name for p in module.extension_points}
        out.capabilities |= codes(module.capabilities)
    out.capabilities |= set(capability_registry().declared_ids)
    return out


def main(argv: list[str]) -> int:
    # composing only asks that these are set; nothing connects
    os.environ.setdefault("TRUSTED_PROXY_NETWORKS", "192.0.2.1/32")
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@127.0.0.1:1/x")
    report = read(ROOT, declared_by_the_app())
    if "--out" in argv:
        Path(argv[argv.index("--out") + 1]).write_text(
            json.dumps(
                {"findings": report.findings, "not_looked": len(report.not_looked)},
                indent=1,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
    names = {(what, name) for _, what, name in report.looked}
    print(f"names looked at: {len(report.looked)} places, {len(names)} names")
    for what in sorted({w for w, _ in names}):
        print(f"  {sum(1 for w, _ in names if w == what):5d}  {what}")
    print(f"not looked at: {len(report.not_looked)} places")
    for what in sorted({w for _, w in report.not_looked}):
        print(f"  {sum(1 for _, w in report.not_looked if w == what):5d}  {what}")
    if "--unread" in argv:
        for place, what in sorted(report.not_looked):
            print(f"  {place}  {what}")
    print(f"findings: {len(report.places)}")
    for wrong, places in sorted(report.places.items()):
        print(f"{wrong}  {', '.join(sorted(places))}")
    return 1 if report.places else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
