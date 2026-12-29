"""The database steps of every module, judged by reading their source.

One head in a module's steps, every predecessor exists, a revision id is used
once and fits the version table, and a step names only its module's schema,
``public`` or one the module openly refers to. That is read from every table,
index, constraint, foreign key and SQL text of a step, whatever the schema is
called; in a module's step a table named without its schema is a fault too,
because it is found only while ``public`` comes first in the search path. The
kernel's and the application's own steps live in ``public`` and may leave it
out. Nothing is run and no database is used.

``owners`` is ``(db_schema, branch_label)`` of the kernel's migration ledger:
the caller imports it, so this file reads source only.
`tests/architecture/test_migration_step_schemas.py` and
`scripts/admission_check.py` both use it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Final

_NAMED: Final = re.compile(r"\bmod_[a-z0-9_]+")
_OPENLY: Final = re.compile(
    r'resolve_depends_on\(|^depends_on = "|to_regclass|information_schema', re.M
)
FOLDERS: Final = (
    "packages/*/src/*/migrations/versions",
    "alembic/versions",
    "app/**/versions",
)
#: No module's: the installation's own, and PostgreSQL's.
_EVERYBODYS: Final = {"public", "information_schema", "pg_catalog", "pg_temp"}
#: The column of the version table is VARCHAR(32).
ID_LIMIT: Final = 32


@dataclass(frozen=True, order=True)
class Fault:
    #: "heads", "missing", "twice", "long", "unread", "schema" (another
    #: module's, not referred to), "nowhere" (a schema no module has), "bare" (a
    #: table named without its schema) or "unseen" (a schema that can't be read)
    kind: str
    file: str
    line: int
    text: str


@dataclass(frozen=True)
class Step:
    path: Path
    text: str
    tree: ast.Module


def steps(root: Path) -> dict[Path, list[Step]]:
    """Folder to its steps. A file that doesn't parse raises SyntaxError."""
    folders = sorted({f for pattern in FOLDERS for f in root.glob(pattern)})
    return {
        folder: [
            Step(path, text, ast.parse(text, filename=str(path)))
            for path in sorted(folder.glob("*.py"))
            for text in (path.read_text(encoding="utf-8"),)
        ]
        for folder in folders
    }


def _assigned(tree: ast.Module, name: str) -> tuple[ast.expr, int] | None:
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return node.value, node.lineno
    return None


def _named(tree: ast.Module) -> Iterator[tuple[str, int]]:
    """Schemas in the step's own text values; what a docstring says is no use."""
    said = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.FunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in said
        ):
            for schema in _NAMED.findall(node.value):
                yield schema, node.lineno


#: Stands in a text for the part that can't be read from the source.
_UNKNOWN: Final = "\x00"
#: More readings of one text than this are not told apart.
_MOST: Final = 400
_SCHEMA_WORDS: Final = {"schema", "source_schema", "referent_schema"}
#: Calls on ``op`` that touch a table, and what names its schema.
_ON_A_TABLE: Final[dict[str, tuple[str, ...]]] = {
    **dict.fromkeys(
        (
            "create_table drop_table rename_table add_column alter_column "
            "drop_column create_index drop_index create_unique_constraint "
            "create_check_constraint drop_constraint create_primary_key "
            "create_exclude_constraint create_table_comment drop_table_comment "
            "batch_alter_table"
        ).split(),
        ("schema",),
    ),
    "create_foreign_key": ("source_schema", "referent_schema"),
}
_NAME: Final = r'(?P<name>"?[\w\x00]+"?(?:\s*\.\s*"?[\w\x00]+"?)?)'
_MAYBE: Final = r"(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?:ONLY\s+)?"
#: Where SQL names a table, an index or a function.
_IN_SQL: Final = tuple(
    re.compile(pattern + _NAME + after, re.I | re.S)
    for pattern, after in (
        (rf"(?<!RETURNS )\bTABLE\s+{_MAYBE}(?!AS\b|IF\b|ONLY\b)", r""),
        (r"\bINSERT\s+INTO\s+", r""),
        (r"\bTRUNCATE\s+(?!TABLE\b|ON\b|OR\b)", r""),
        (r"\bUPDATE\s+(?:ONLY\s+)?", r"(?=(?:\s+(?:AS\s+)?\w+)?\s+SET\b)"),
        (
            r"(?<!DISTINCT )\b(?:FROM|JOIN)\s+(?:ONLY\s+)?"
            r"(?!LATERAL\b|SELECT\b|ONLY\b)",
            r"(?![\w\x00\"]|\s*\.)(?P<call>\s*\()?",
        ),
        (r"\bREFERENCES\s+", r""),
        (rf"\bINDEX\s+(?:CONCURRENTLY\s+)?{_MAYBE}[\w\x00]+\s+ON\s+(?:ONLY\s+)?", r""),
        (rf"\b(?:DROP|ALTER)\s+INDEX\s+(?:CONCURRENTLY\s+)?{_MAYBE}", r""),
        (rf"\b(?:DROP\s+TRIGGER|POLICY)\s+{_MAYBE}[\w\x00]+\s+ON\s+", r""),
        (r"\bTRIGGER\s+[\w\x00]+\s+(?:BEFORE|AFTER|INSTEAD)\b[^;]*?\bON\s+", r""),
        (rf"\bFUNCTION\s+{_MAYBE}", r"(?=\s*\()"),
    )
)
#: Tables after the first: LOCK TABLE a, b IN ... MODE.
_MORE: Final = re.compile(
    rf"\b(?:LOCK(?:\s+TABLE)?|(?:DROP|TRUNCATE)\s+TABLE)\s+{_MAYBE}"
    r"(?P<names>[\w\x00\".]+(?:\s*,\s*[\w\x00\".]+)+)",
    re.I,
)
_GRANT: Final = re.compile(
    r"\b(?:GRANT|REVOKE)\s[^;]*?\bON\s+(?P<kind>TABLE\s|FUNCTION\s|SEQUENCE\s|SCHEMA\s"
    r"|ALL\s+\w+\s+IN\s+SCHEMA\s|\w+\s+(?=[\w\x00.\"]+\s*(?:TO|FROM)\b))?"
    r"\s*(?P<names>[^;]*?)\s+(?:TO|FROM)\s",
    re.I | re.S,
)
#: A statement about rights: its FROM and TO name roles.
_RIGHTS: Final = re.compile(r"\b(?:GRANT|REVOKE)\s[^;]*(?:;|$)", re.I)
#: What a statement names itself: a WITH part, or a trigger's changed rows.
_OWN_NAMES: Final = re.compile(
    r"\b(\w+)\s*(?:\([^()]*\)\s*)?AS\s+(?:NOT\s+)?(?:MATERIALIZED\s*)?\(|"
    r"\bTABLE\s+AS\s+(\w+)|\bTEMP(?:ORARY)?\s+TABLE\s+(\w+)",
    re.I,
)
_SQL: Final = re.compile(
    r"(?:\s|--[^\n]*\n)*(?:ALTER|COMMENT|CREATE|DELETE|DO|DROP|GRANT|INSERT|LOCK|"
    r"REVOKE|SELECT|SET|TRUNCATE|UPDATE|WITH)\s"
)
#: What runs its first value, whatever it looks like.
_RUNS: Final = {"execute", "scalar", "scalars"}


#: How to get from a value to what a name holds: "each" of it, or its nth part.
_Way = tuple[str | int, ...]
_Held = list[tuple[ast.expr, _Way]]
_LISTED = ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp


@dataclass(frozen=True)
class _File:
    """One source file: what stands above each part, and what its names hold."""

    path: Path
    text: str
    tree: ast.Module
    above: dict[int, ast.AST]
    functions: dict[str, ast.FunctionDef]
    #: (the function, loop or file that gives the name, the name)
    held: dict[tuple[int, str], _Held]


def _keep(
    held: dict[tuple[int, str], _Held],
    by: ast.AST,
    target: ast.expr,
    value: ast.expr,
    way: _Way = (),
) -> None:
    if isinstance(target, ast.Name):
        held.setdefault((id(by), target.id), []).append((value, way))
    elif isinstance(target, ast.Tuple | ast.List):
        for place, part in enumerate(target.elts):
            _keep(held, by, part, value, (*way, place))


def _file(path: Path, text: str, tree: ast.Module) -> _File:
    nodes = list(ast.walk(tree))
    above = {id(child): node for node in nodes for child in ast.iter_child_nodes(node)}
    functions = {node.name: node for node in nodes if isinstance(node, ast.FunctionDef)}
    held: dict[tuple[int, str], _Held] = {}

    def scope(node: ast.AST) -> ast.AST:
        while not isinstance(node, ast.FunctionDef) and id(node) in above:
            node = above[id(node)]
        return node

    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                _keep(held, scope(node), target, node.value)
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value:
            _keep(held, scope(node), node.target, node.value)
        elif isinstance(node, ast.For):
            _keep(held, node, node.target, node.iter, ("each",))
        elif isinstance(node, _LISTED):
            for loop in node.generators:
                _keep(held, node, loop.target, loop.iter, ("each",))
    return _File(path, text, tree, above, functions, held)


#: Module names of this repository already looked for, and their files.
_Known = dict[str, _File | None]


def _module(source: Path, name: str, known: _Known) -> _File | None:
    """The file of a module of this repository; ``None``: it is not one."""
    if name not in known:
        path = next(source.glob(f"*/src/{name.replace('.', '/')}.py"), None)
        known[name] = None
        if path is not None:
            text = path.read_text(encoding="utf-8")
            known[name] = _file(path, text, ast.parse(text, filename=str(path)))
    return known[name]


class _Reader:
    """What the names of one step can hold, without running it. A constant or a
    function the step takes from another file of the repository is read there."""

    def __init__(self, step: Step, known: _Known) -> None:
        own = _file(step.path, step.text, step.tree)
        self.files = [own]
        #: what the step's calls give a function: (the function, its name for it)
        self.held: dict[tuple[int, str], _Held] = {}
        #: the same, of the calls being read now
        self.calls: list[dict[tuple[int, str], _Held]] = []
        #: the name a file knows it by -> where it is written
        self.taken: dict[tuple[int, str], tuple[_File, str]] = {}
        #: what runs in the step: the step, and functions of a migrations folder
        self.runs: list[tuple[_File, ast.AST]] = [(own, step.tree)]
        source = next((p for p in step.path.parents if p.name == "packages"), None)
        if source is not None:
            self._take(own, source, known)
        self._follow()

    def _take(self, file: _File, source: Path, known: _Known) -> None:
        for node in ast.walk(file.tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("dotmac_"):
                continue
            other = _module(source, node.module, known)
            for name in node.names:
                whole = _module(source, f"{node.module}.{name.name}", known)
                where = whole or other
                if where is None or where is file:
                    continue
                said = "" if whole else name.name
                self.taken[id(file.tree), name.asname or name.name] = (where, said)
                if all(where is not one for one in self.files):
                    self.files.append(where)

    def _follow(self) -> None:
        """What each call gives a function; a function of a migrations folder
        runs with the step that calls it."""
        reached = [body for _, body in self.runs]
        for body in reached:
            for node in ast.walk(body):
                found = self.function_of(node) if isinstance(node, ast.Call) else None
                if found is None or not isinstance(node, ast.Call):
                    continue
                where, function = found
                self._given(self.held, node, function)
                if where is self.files[0] or any(one is function for one in reached):
                    continue
                reached.append(function)
                if where.path.parent.name == "migrations":
                    self.runs.append((where, function))

    def _over(self, node: ast.AST) -> ast.AST | None:
        for file in self.files:
            if id(node) in file.above:
                return file.above[id(node)]
        return None

    def _root(self, node: ast.AST) -> ast.AST:
        while (above := self._over(node)) is not None:
            node = above
        return node

    def function_of(self, call: ast.Call) -> tuple[_File, ast.FunctionDef] | None:
        """The function called, where this repository's source has it."""
        root, func = id(self._root(call)), call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            where, said = self.taken.get((root, func.value.id), (None, "x"))
            name = func.attr
            if where is None or said:
                return None
        elif isinstance(func, ast.Name):
            where = next((one for one in self.files if id(one.tree) == root), None)
            name = func.id
            if where is not None and name not in where.functions:
                where, name = self.taken.get((root, name), (None, ""))
            if where is None:
                return None
        else:
            return None
        function = where.functions.get(name)
        return None if function is None else (where, function)

    def _look(self, by: ast.AST, name: str) -> _Held:
        key = (id(by), name)
        # inside a function being read, what this one call gave it
        now = next((held for held in reversed(self.calls) if key in held), self.held)
        found = list(now.get(key, ()))
        for file in self.files:
            found += file.held.get(key, ())
        return found

    def _given(
        self,
        held: dict[tuple[int, str], _Held],
        call: ast.Call,
        function: ast.FunctionDef,
    ) -> None:
        args = function.args
        late = args.args[len(args.args) - len(args.defaults) :]
        said = {word.arg for word in call.keywords}
        said |= {arg.arg for arg in args.args[: len(call.args)]}
        for arg, value in (
            *zip(late, args.defaults, strict=True),
            *zip(args.kwonlyargs, args.kw_defaults, strict=True),
        ):
            if value is not None and arg.arg not in said:
                _keep(held, function, ast.Name(arg.arg), value)
        for place, arg in enumerate(function.args.args):
            given = call.args[place : place + 1]
            if not given or any(
                isinstance(one, ast.Starred) for one in call.args[: place + 1]
            ):
                break
            _keep(held, function, ast.Name(arg.arg), given[0])
        listed = function.args.vararg
        if listed is not None:
            rest = call.args[len(function.args.args) :]
            for value in rest:
                way: _Way = ()
                if isinstance(value, ast.Starred):
                    value, way = value.value, ("each",)
                held.setdefault((id(function), f"*{listed.arg}"), []).append(
                    (value, way)
                )
        for word in call.keywords:
            if word.arg is not None:
                _keep(held, function, ast.Name(word.arg), word.value)

    def _holds(self, name: ast.Name, listed: bool = False) -> _Held:
        """What the nearest loop, function or file gives the name; ``listed``:
        what each of a ``*name`` is."""
        asked = f"*{name.id}" if listed else name.id
        below: ast.AST = name
        while (node := self._over(below)) is not None:
            found = self._look(node, asked)
            # what a loop runs over is read before it gives its name
            if found and getattr(node, "iter", None) is not below:
                return found
            below = node
        where, said = self.taken.get((id(below), name.id), (None, ""))
        if where is None or not said:
            return []
        return self._look(where.tree, said)

    def _attribute(self, node: ast.Attribute) -> _Held:
        """What ``module.NAME`` holds."""
        if not isinstance(node.value, ast.Name):
            return []
        where, said = self.taken.get((id(self._root(node)), node.value.id), (None, "x"))
        if where is None or said:
            return []
        return self._look(where.tree, node.attr)

    def _parts(
        self, node: ast.expr, way: Sequence[str | int], seen: frozenset[int]
    ) -> list[ast.expr | None]:
        """The values at the end of ``way``; ``None``: one that can't be read."""
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            place = node.slice.value
            if isinstance(place, int) and place >= 0:
                return self._parts(node.value, (place, *way), seen)
            return [None]
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Dict):
            return [
                part
                for value in node.value.values
                for part in self._parts(value, way, seen)
            ]
        if isinstance(node, ast.Name | ast.Attribute):
            if isinstance(node, ast.Attribute):
                held = self._attribute(node)
            elif way and way[0] == "each" and self._holds(node, listed=True):
                held, way = self._holds(node, listed=True), way[1:]
            else:
                held = self._holds(node)
            held = [one for one in held if id(one[0]) not in seen]
            return [
                part
                for value, first in held
                for part in self._parts(value, (*first, *way), seen | {id(value)})
            ] or [None]
        if not way:
            return [node]
        found = self.function_of(node) if isinstance(node, ast.Call) else None
        if found is not None and id(found[1]) not in seen:
            return [
                part
                for one in ast.walk(found[1])
                if isinstance(one, ast.Return) and one.value is not None
                for part in self._parts(one.value, way, seen | {id(found[1])})
            ] or [None]
        if isinstance(node, _LISTED) and way[0] == "each":
            if isinstance(node, ast.DictComp):
                return self._parts(node.key, way[1:], seen)
            return self._parts(node.elt, way[1:], seen)
        if isinstance(node, ast.IfExp):
            return [
                *self._parts(node.body, way, seen),
                *self._parts(node.orelse, way, seen),
            ]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.BitOr):
            return [
                *self._parts(node.left, way, seen),
                *self._parts(node.right, way, seen),
            ]
        here, rest = way[0], way[1:]
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            parts = node.elts
            if isinstance(here, int):
                parts = parts[here : here + 1]
            listed: list[ast.expr | None] = []
            for part in parts:
                if isinstance(part, ast.Starred):
                    listed += self._parts(part.value, way, seen)
                else:
                    listed += self._parts(part, rest, seen)
            return listed or ([] if here == "each" else [None])
        if isinstance(node, ast.Dict) and here == "each":
            return [
                part
                for key in node.keys
                for part in ([None] if key is None else self._parts(key, rest, seen))
            ]
        if isinstance(node, ast.Call) and here == "each":
            func = node.func
            if isinstance(func, ast.Name) and node.args:
                if func.id in {"sorted", "tuple", "list", "set", "reversed"}:
                    return self._parts(node.args[0], way, seen)
                if func.id == "enumerate" and rest and rest[0] == 1:
                    return self._parts(node.args[0], ("each", *rest[1:]), seen)
            if isinstance(func, ast.Attribute) and func.attr in {
                "items",
                "keys",
                "values",
            }:
                return [
                    part
                    for held in self._parts(func.value, (), seen)
                    for part in self._entries(held, func.attr, rest, seen)
                ]
        return [None]

    def _entries(
        self,
        held: ast.expr | None,
        asked: str,
        rest: Sequence[str | int],
        seen: frozenset[int],
    ) -> list[ast.expr | None]:
        if not isinstance(held, ast.Dict):
            return [None]
        found: list[ast.expr | None] = []
        for key, value in zip(held.keys, held.values, strict=True):
            entry: ast.expr | None = value
            if asked == "items" and key is not None:
                entry = ast.Tuple([key, value])
            elif asked == "keys":
                entry = key
            found += [None] if entry is None else self._parts(entry, rest, seen)
        return found

    def texts(self, node: ast.expr, seen: frozenset[int] = frozenset()) -> list[str]:
        """Every text ``node`` can be, `_UNKNOWN` for what isn't said here."""
        if isinstance(node, ast.Constant):
            return [] if node.value is None else [str(node.value)]
        if isinstance(node, ast.Name | ast.Attribute | ast.Subscript):
            return self._told(
                text
                for part in self._parts(node, (), seen)
                for text in (
                    [_UNKNOWN]
                    if part is None or id(part) in seen
                    else self.texts(part, seen | {id(part)})
                )
            )
        if isinstance(node, ast.JoinedStr):
            return self._joined(
                [
                    self.texts(
                        part.value if isinstance(part, ast.FormattedValue) else part,
                        seen,
                    )
                    for part in node.values
                ]
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._joined(
                [self.texts(node.left, seen), self.texts(node.right, seen)]
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return [re.sub(r"%s", _UNKNOWN, one) for one in self.texts(node.left, seen)]
        if isinstance(node, ast.IfExp):
            test = node.test
            if isinstance(test, ast.Name):
                kinds = {
                    bool(part.value) if isinstance(part, ast.Constant) else None
                    for part in self._parts(test, (), seen)
                }
                if kinds in ({True}, {False}):
                    return self.texts(node.body if True in kinds else node.orelse, seen)
            held = self.texts(node.body, seen)
            if (
                isinstance(test, ast.Compare)
                and isinstance(test.ops[0], ast.In)
                and isinstance(test.left, ast.Constant)
                and isinstance(test.left.value, str)
                and ast.dump(test.comparators[0]) == ast.dump(node.body)
            ):  # ``to if "." in to else ...``
                held = [one for one in held if test.left.value in one]
            return self._told([*held, *self.texts(node.orelse, seen)])
        if isinstance(node, ast.Call):
            return self._called(node, seen)
        return [_UNKNOWN]

    def _called(self, node: ast.Call, seen: frozenset[int]) -> list[str]:
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else ""
        if isinstance(func, ast.Name):
            name = func.id
        found = self.function_of(node)
        if name not in {"module_schema", "qualified"} and found is not None:
            function = found[1]
            if id(function) in seen:
                return [_UNKNOWN]
            given: dict[tuple[int, str], _Held] = {}
            self._given(given, node, function)
            self.calls.append(given)
            try:
                return self._told(
                    text
                    for one in ast.walk(function)
                    if isinstance(one, ast.Return) and one.value is not None
                    for text in self.texts(one.value, seen | {id(function)})
                )
            finally:
                self.calls.pop()
        if name == "module_schema" and node.args:
            return [f"mod_{one}" for one in self.texts(node.args[0], seen)]
        if name == "qualified" and len(node.args) == 2:
            schema, table = (self.texts(one, seen) for one in node.args)
            return self._joined([schema, ["."], table])
        if name in {"text", "DDL", "dedent"} and node.args:
            return self.texts(node.args[0], seen)
        if isinstance(func, ast.Attribute):
            if name == "format":
                return [
                    re.sub(r"\{\w*\}", _UNKNOWN, one)
                    for one in self.texts(func.value, seen)
                ]
            if name in {"strip", "replace", "bindparams", "lower"}:
                return self.texts(func.value, seen)
            if name == "join" and node.args:
                listed = node.args[0]
                if isinstance(listed, ast.GeneratorExp | ast.ListComp):
                    return self.texts(listed.elt, seen)
                parts = self._parts(listed, ("each",), seen)
                between = self.texts(func.value, seen)[:1] or [""]
                return self._joined(
                    [
                        self._joined([between if place else [""], one])
                        for place, part in enumerate(parts)
                        for one in (
                            [_UNKNOWN] if part is None else self.texts(part, seen),
                        )
                    ]
                )
        return [_UNKNOWN]

    @staticmethod
    def _told(found: Iterable[str]) -> list[str]:
        return list(dict.fromkeys(found))[:_MOST]

    def _joined(self, parts: Sequence[list[str]]) -> list[str]:
        many = 1
        for part in parts:
            many *= max(len(part), 1)
        if many > _MOST:
            # each part's readings one after the other, beside the others' first
            first = [(part or [""])[0] for part in parts]
            return self._told(
                "".join([*first[:place], one, *first[place + 1 :]])
                for place, part in enumerate(parts)
                for one in part
            )
        return self._told(
            "".join(one) for one in product(*[part or [""] for part in parts])
        )


def _sql_names(text: str) -> Iterator[tuple[str | None, str]]:
    """``(schema, name)`` of what a statement touches; ``None``: no schema said."""
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"'(?:[^']|'')*'", "''", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(
        r"\b(?:EXTRACT|TRIM|SUBSTRING) ?\([^()]*? FROM ", "(", text, flags=re.I
    )
    own = {name.lower() for found in _OWN_NAMES.findall(text) for name in found if name}
    others = _RIGHTS.sub(" ", text)
    said: list[tuple[str, bool]] = [
        (match["name"], False)
        for pattern in _IN_SQL
        for match in pattern.finditer(others)
        # a function's result, not a table: PostgreSQL's own need no schema
        if "." in match["name"] or not match.groupdict().get("call")
    ]
    for match in _MORE.finditer(others):
        said += [(one.strip(), False) for one in match["names"].split(",")]
    for match in _GRANT.finditer(text):
        whole = "SCHEMA" in (match["kind"] or "").upper()
        # a function's arguments are types, not names
        names = re.sub(r"\([^()]*\)", "", match["names"])
        said += [(one.strip(), whole) for one in names.split(",") if one.strip()]
    for name, whole in said:
        parts = [part.strip(' "') for part in name.split(".")]
        if whole:
            yield parts[0], "everything in it"
        elif len(parts) > 1:
            yield parts[0], parts[1]
        elif not parts[0].lower().startswith("pg_") and parts[0].lower() not in own:
            yield None, parts[0]


_Touch = tuple[str | None, str, Path, int]


def _touched(step: Step, known: _Known) -> Iterator[_Touch]:
    """``(schema, what, file, line)`` of every table, index, constraint, foreign
    key and SQL text of a step; the schema is ``None`` where none is said."""
    reader = _Reader(step, known)
    for file, body in reader.runs:
        for schema, what, line in _read(reader, body):
            if file.path != step.path and _OPENLY.search(file.text):
                # it asks itself whether the other module is there
                if schema is not None and schema.startswith("mod_"):
                    continue
            yield schema, what, file.path, line


def _read(reader: _Reader, tree: ast.AST) -> Iterator[tuple[str | None, str, int]]:
    said = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.FunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    run: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield from _of_call(reader, node)
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in _RUNS
                and node.args
            ):
                run |= {id(node.args[0]), *(id(one) for one in ast.walk(node.args[0]))}
                for text in reader.texts(node.args[0]):
                    for schema, name in _sql_names(text):
                        yield schema, name, node.lineno
        if isinstance(node, ast.JoinedStr | ast.BinOp):
            # the pieces are read with the whole
            said |= {id(child) for child in ast.walk(node) if child is not node}
        is_text = isinstance(node, ast.JoinedStr | ast.BinOp) or (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
        if is_text and isinstance(node, ast.expr) and id(node) not in said | run:
            for text in reader.texts(node):
                if _SQL.match(text):
                    for schema, name in _sql_names(text):
                        yield schema, name, node.lineno


def _of_call(reader: _Reader, node: ast.Call) -> Iterator[tuple[str | None, str, int]]:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else ""
    if isinstance(func, ast.Name):
        name = func.id
    words = {word.arg: word.value for word in node.keywords if word.arg}
    on_op = (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "op"
    )
    needed = _ON_A_TABLE.get(name, ()) if on_op else ()
    of_alchemy = isinstance(func, ast.Name) or (
        isinstance(func.value, ast.Name) and func.value.id in {"sa", "sqlalchemy"}
        if isinstance(func, ast.Attribute)
        else False
    )
    if name in {"table", "Table"} and node.args and of_alchemy:
        needed = ("schema",)
    for word in sorted(_SCHEMA_WORDS & words.keys() | set(needed)):
        value = words.get(word)
        if value is None and None in {one.arg for one in node.keywords}:
            yield _UNKNOWN, name, node.lineno  # **words
            continue
        said: list[str | None] = [] if value is None else [*reader.texts(value)]
        for schema in said or [None]:
            yield schema, name, node.lineno
    if name == "ForeignKey" and node.args:
        targets = reader.texts(node.args[0])
    elif name == "ForeignKeyConstraint" and len(node.args) > 1:
        targets = [
            text
            for part in reader._parts(node.args[1], ("each",), frozenset())
            for text in ([_UNKNOWN] if part is None else reader.texts(part))
        ]
    else:
        return
    for target in targets:
        parts = target.split(".")
        yield (parts[0] if len(parts) > 2 else None), target, node.lineno


def _labels(tree: ast.Module) -> set[str]:
    found = _assigned(tree, "branch_labels")
    if found is None:
        return set()
    return {
        value.value
        for value in ast.walk(found[0])
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    }


def schema_faults(
    root: Path,
    owners: Iterable[tuple[str | None, str | None]],
    lineages: dict[Path, list[Step]],
) -> list[Fault]:
    """Steps naming a schema their module neither owns nor refers to, and steps
    of a module naming a table without its schema."""
    owners = list(owners)
    real = {schema for schema, _ in owners if schema}
    faults: set[Fault] = set()
    known: _Known = {}
    for found in lineages.values():
        labels = {label for step in found for label in _labels(step.tree)}
        own = {schema for schema, label in owners if schema and label in labels}
        #: the kernel's and the application's steps live in ``public``
        host = any(schema is None and label in labels for schema, label in owners)
        named: dict[Step, dict[str, int]] = {}
        for step in found:
            lines: dict[str, int] = {}
            for schema, what, file, line in _touched(step, known):
                path = file.relative_to(root).as_posix()
                if schema is None:
                    if not host:
                        faults.add(Fault("bare", path, line, f"no schema for {what}"))
                elif _UNKNOWN in schema:
                    faults.add(
                        Fault("unseen", path, line, f"schema not readable for {what}")
                    )
                elif schema not in own | _EVERYBODYS:
                    lines[schema] = min(line, lines.get(schema, line))
            for schema, line in _named(step.tree):
                if schema not in own:
                    lines[schema] = min(line, lines.get(schema, line))
            named[step] = lines
        open_to = {
            schema
            for step, lines in named.items()
            if _OPENLY.search(step.text)
            for schema in lines
            if schema in real
        }
        faults |= {
            Fault(
                "schema" if schema in real else "nowhere",
                step.path.relative_to(root).as_posix(),
                line,
                f"names {schema}",
            )
            for step, lines in named.items()
            for schema, line in lines.items()
            if schema not in open_to
        }
    return sorted(faults)


def graph_faults(root: Path, lineages: dict[Path, list[Step]]) -> list[Fault]:
    """Heads, predecessors and revision ids."""
    faults: list[Fault] = []
    used_at: dict[str, list[tuple[str, int]]] = {}
    graphs: dict[Path, dict[str, tuple[list[str], str, int]]] = {}
    for folder, found in lineages.items():
        graph = graphs[folder] = {}
        for step in found:
            said = _assigned(step.tree, "revision")
            if said is None:
                continue
            path = step.path.relative_to(root).as_posix()
            below = _assigned(step.tree, "down_revision")
            try:
                revision = ast.literal_eval(said[0])
                down = ast.literal_eval(below[0]) if below else None
            except ValueError:
                faults.append(
                    Fault("unread", path, said[1], "revision is not a plain value")
                )
                continue
            downs = [down] if isinstance(down, str) else list(down or [])
            graph[revision] = (downs, path, below[1] if below else said[1])
            used_at.setdefault(revision, []).append((path, said[1]))
            if len(revision) > ID_LIMIT:
                faults.append(
                    Fault(
                        "long",
                        path,
                        said[1],
                        f"revision id of {len(revision)} characters, {ID_LIMIT} max",
                    )
                )
    for graph in graphs.values():
        below_one = {d for downs, _, _ in graph.values() for d in downs}
        heads = sorted(set(graph) - below_one)
        if graph and len(heads) != 1:
            for head in heads or sorted(graph):
                _, path, line = graph[head]
                faults.append(
                    Fault("heads", path, line, f"one of {len(heads)} heads: {heads}")
                )
        for downs, path, line in graph.values():
            faults += [
                Fault("missing", path, line, f"predecessor {down!r} does not exist")
                for down in downs
                if down not in used_at
            ]
    faults += [
        Fault("twice", path, line, f"revision id {revision!r} is used twice")
        for revision, places in used_at.items()
        if len(places) > 1
        for path, line in places
    ]
    return faults
