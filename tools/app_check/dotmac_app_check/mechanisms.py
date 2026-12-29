"""Where a job's mechanism is, and where it is only used, read from the source.

A job's signature is data in ``rules.toml``. A file's name alone never counts:
a business feature may have the job's word in it without doing the job.

Counted are the lines of the definitions that match (the class or function with
its decorators, the table), and a whole file only when everything in it belongs
to the mechanism. A reference to one of those definitions from other code is not
a definition: it is a place that still calls the mechanism.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from dotmac_app_check import cuts, exports, scripts
from dotmac_app_check.source import App, Module, _files, _module

_WRITES = frozenset({"insert", "update", "delete", "pg_insert", "sqlite_insert"})
_ROUTE = frozenset(
    {"get", "post", "put", "patch", "delete", "api_route", "route", "add_api_route"}
)
_SQL = r"(?:insert\s+into|update|delete\s+from)"
_SQL_READ = r"(?:insert\s+into|update|delete\s+from|from|join)"
_TABLE = r'\s+(?:only\s+)?(?:"?\w+"?\.)?"?(\w+)"?'
_SQL_WRITE = re.compile(_SQL + _TABLE, re.IGNORECASE)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    return ""


def _text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


@dataclass(frozen=True)
class Facts:
    path: str
    name: str
    lines: int
    imports: frozenset[str]
    #: Tables this file declares.
    declares: frozenset[str]
    #: Only imports and ``__all__``: a package index or a re-export.
    index: bool
    #: Names this file writes (a constructor or a write statement) and reads.
    written: frozenset[str]
    used: frozenset[str]
    defines: frozenset[str]
    calls: frozenset[str]
    routes: frozenset[str]
    strings: tuple[str, ...]


def _module_name(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _imports(module: Module) -> frozenset[str]:
    found = set(module.imports)
    parts = _module_name(module.path).split(".")
    if module.path.endswith("__init__.py"):
        parts.append("")
    for node in ast.walk(module.tree) if module.tree else ():
        if isinstance(node, ast.ImportFrom) and node.level:
            base = parts[: -node.level] + ([node.module] if node.module else [])
            found.add(".".join(base))
            found.update(".".join([*base, a.name]) for a in node.names)
    return frozenset(found)


def _table_names(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """(name in Python, table name) for each table the file declares."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if (
                    isinstance(item, ast.Assign)
                    and any(_dotted(t) == "__tablename__" for t in item.targets)
                    and (table := _text(item.value))
                ):
                    yield node.name, table
        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _dotted(node.value.func).rsplit(".", 1)[-1] == "Table"
            and node.value.args
            and (table := _text(node.value.args[0]))
        ):
            for target in node.targets:
                yield _dotted(target), table


def _is_index(module: Module) -> bool:
    if module.path.endswith("__init__.py"):
        return True
    body = module.tree.body if module.tree else []
    return bool(body) and all(
        isinstance(item, ast.Import | ast.ImportFrom)
        or (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant))
        or (
            isinstance(item, ast.Assign)
            and [_dotted(t) for t in item.targets] == ["__all__"]
        )
        for item in body
    )


def _facts(module: Module) -> Facts:
    written: set[str] = set()
    used: set[str] = set()
    defines: set[str] = set()
    calls: set[str] = set()
    routes: set[str] = set()
    strings: list[str] = []
    docstrings: set[int] = set()
    tree = module.tree
    for node in ast.walk(tree) if tree else ():
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            docstrings.add(id(node.value))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            defines.add(node.name)
            calls.update(_dotted(d) for d in node.decorator_list)
        elif isinstance(node, ast.Call):
            called = _dotted(node.func)
            last = called.rsplit(".", 1)[-1]
            calls.add(called)
            names = {
                inner.id
                for argument in (*node.args, *(k.value for k in node.keywords))
                for inner in ast.walk(argument)
                if isinstance(inner, ast.Name)
            }
            used.update(names, called.split("."))
            written.add(last)
            if last in _WRITES:
                written.update(names)
                written.update(called.split("."))
            if last in _ROUTE and node.args and (path := _text(node.args[0])):
                if path.startswith("/"):
                    routes.add(path)
            if last == "APIRouter":
                routes.update(
                    path
                    for k in node.keywords
                    if k.arg == "prefix" and (path := _text(k.value))
                )
        text = _text(node)
        if isinstance(node, ast.Module):
            defines.update(
                _dotted(target)
                for item in node.body
                if isinstance(item, ast.Assign)
                for target in item.targets
            )
        if text is not None and id(node) not in docstrings:
            strings.append(text)
    return Facts(
        module.path,
        _module_name(module.path),
        module.lines,
        _imports(module),
        frozenset(table for _, table in _table_names(tree)) if tree else frozenset(),
        _is_index(module),
        frozenset(written),
        frozenset(used),
        frozenset(defines),
        frozenset(calls),
        frozenset(routes),
        tuple(strings),
    )


_DEFINITION = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


# Two digits are a month or an hour; record numbers are written wider.
_PADDED = re.compile(r"0([3-9]|[1-9]\d+)d?$")
_PERCENT = re.compile(r"%0([3-9]|[1-9]\d+)d")


def _adds_one(node: ast.AST) -> bool:
    return any(
        isinstance(inner, ast.BinOp)
        and isinstance(inner.op, ast.Add)
        and any(
            isinstance(side, ast.Constant) and side.value == 1
            for side in (inner.left, inner.right)
        )
        for inner in ast.walk(node)
    )


def _padded(node: ast.AST) -> Iterator[ast.AST]:
    """The values written here with leading zeros."""
    if isinstance(node, ast.FormattedValue) and isinstance(
        node.format_spec, ast.JoinedStr
    ):
        spec = "".join(_text(part) or "" for part in node.format_spec.values)
        if _PADDED.match(spec):
            yield node.value
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        width = node.args[0] if node.args else None
        short = isinstance(width, ast.Constant) and width.value in (1, 2)
        if node.func.attr == "zfill" and not short:
            yield node.func.value
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if _PERCENT.search(_text(node.left) or ""):
            yield node.right


@dataclass(frozen=True)
class Counting:
    """How a number is told from the code that works it out."""

    sql: re.Pattern | None = None
    counter: re.Pattern | None = None
    code_prefix: re.Pattern | None = None
    step_name: re.Pattern | None = None
    #: A value taken from a database sequence.
    sequence: re.Pattern | None = None


def _last(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _identifiers(node: ast.AST) -> Iterator[str]:
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name):
            yield inner.id
        elif isinstance(inner, ast.Attribute):
            yield inner.attr


def _aggregate(node: ast.AST, rows: set[str]) -> bool:
    """A highest value or a count asked of the database."""
    if not isinstance(node, ast.Call):
        return False
    called = _dotted(node.func)
    if called.endswith(("func.max", "func.count")):
        return True
    # `query.count()`; `list.count(x)` takes what it counts.
    if isinstance(node.func, ast.Attribute) and node.func.attr == "count":
        return not node.args
    if called == "len" and node.args:
        return any(
            (isinstance(inner, ast.Call) and _last(inner) in {"all", "scalars"})
            or (isinstance(inner, ast.Name) and inner.id in rows)
            for inner in ast.walk(node.args[0])
        )
    return False


#: Calls that hand on the count they are given.
_PASSES = frozenset(
    {
        "int",
        "coalesce",
        "scalar",
        "scalar_one",
        "scalar_one_or_none",
        "select",
        "query",
        "execute",
    }
)


def _is_count(node: ast.AST, rows: set[str], held: set[str]) -> bool:
    """Whether the value is the count or highest value itself, not something
    merely built with it."""
    if _aggregate(node, rows):
        return True
    if isinstance(node, ast.Name):
        return node.id in held
    parts: list[ast.AST] = []
    if isinstance(node, ast.BoolOp):
        parts = node.values
    elif isinstance(node, ast.IfExp):
        parts = [node.body, node.orelse]
    elif isinstance(node, ast.Await | ast.NamedExpr):
        parts = [node.value]
    elif isinstance(node, ast.Call):
        if _last(node) in _PASSES:
            parts = list(node.args)
        if isinstance(node.func, ast.Attribute):
            parts.append(node.func.value)
    return any(_is_count(part, rows, held) for part in parts)


def _held(node: ast.AST) -> tuple[list, set[str], set[str]]:
    """(assignments, names holding rows, names holding a count) of a function."""
    assigns = [
        (inner.targets if isinstance(inner, ast.Assign) else [inner.target], inner)
        for inner in _own(node)
        if isinstance(inner, ast.Assign | ast.AnnAssign | ast.NamedExpr)
        and inner.value is not None
    ]
    rows: set[str] = set()
    held: set[str] = set()
    for _ in range(2):
        for targets, inner in assigns:
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if any(
                isinstance(p, ast.Call) and _last(p) in {"all", "scalars"}
                for p in ast.walk(inner.value)
            ):
                rows |= names
            if _is_count(inner.value, rows, held):
                held |= names
    return assigns, rows, held


def counted_names(node: ast.AST) -> set[str]:
    """Names a function fills with a count or highest value."""
    return _held(node)[2]


def _adds_to(inner: ast.AST) -> ast.AST | None:
    """The target of `x += 1`."""
    if (
        isinstance(inner, ast.AugAssign)
        and isinstance(inner.op, ast.Add)
        and isinstance(inner.value, ast.Constant)
        and inner.value.value == 1
    ):
        return inner.target
    return None


def _counted_as_a_step(said: set[str], assigns: list, counting: Counting) -> bool:
    """Whether what was counted is a step within one record."""
    for targets, a in assigns:
        if said & {t.id for t in targets if isinstance(t, ast.Name)}:
            said.update(_identifiers(a.value))
    step = counting.step_name
    return bool(step and any(step.search(name) for name in said))


def _one_more(node: ast.stmt, counting: Counting) -> bool:
    """One added to a highest value or a count, directly or through a name."""
    assigns, rows, held = _held(node)
    for inner in _own(node):
        target = _adds_to(inner)
        if isinstance(target, ast.Name) and target.id in held:
            if not _counted_as_a_step({target.id}, assigns, counting):
                return True
    # `existing + 1 > limit` asks whether there is room; it numbers nothing.
    compared = {
        id(side)
        for inner in _own(node)
        if isinstance(inner, ast.Compare)
        for side in (inner.left, *inner.comparators)
    }
    for inner in _own(node):
        if id(inner) in compared:
            continue
        if not (isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Add)):
            continue
        for one, other in ((inner.left, inner.right), (inner.right, inner.left)):
            if not (isinstance(one, ast.Constant) and one.value == 1):
                continue
            parts = list(ast.walk(other))
            # Pages of a count are arithmetic, not the next number.
            if any(isinstance(p, ast.BinOp) for p in parts):
                continue
            if not _is_count(other, rows, held):
                continue
            # What the count was taken of says what is counted.
            said = set(_identifiers(other))
            said.update(
                t.id
                for targets, a in assigns
                if any(inner is p for p in ast.walk(a.value))
                for t in targets
                if isinstance(t, ast.Name)
            )
            if not _counted_as_a_step(said, assigns, counting):
                return True
    return False


def _moves_counter(node: ast.stmt, counting: Counting) -> bool:
    """A kept counter moved on: `row.next_number += 1` in any spelling."""
    if not counting.counter:
        return False
    for inner in _own(node):
        target = value = None
        if isinstance(inner, ast.AugAssign) and isinstance(inner.op, ast.Add):
            if isinstance(inner.target, ast.Attribute):
                target, value = inner.target.attr, inner.value
        elif isinstance(inner, ast.Assign) and _adds_one(inner.value):
            for t in inner.targets:
                if isinstance(t, ast.Attribute):
                    target, value = t.attr, inner.value
        elif isinstance(inner, ast.keyword) and inner.arg:
            # `.values(next_number=Series.next_number + 1)`
            if inner.arg in set(_identifiers(inner.value)):
                target, value = inner.arg, inner.value
        if (
            target
            and counting.counter.search(target)
            and (
                _adds_one(value)
                or (isinstance(value, ast.Constant) and value.value == 1)
            )
        ):
            return True
    return False


#: Calls whose answer was made on the spot, by chance, clock or counter.
_MADE_HERE = frozenset(
    {
        "uuid1",
        "uuid4",
        "token_hex",
        "token_urlsafe",
        "randint",
        "randbelow",
        "randrange",
        "choice",
        "choices",
        "now",
        "utcnow",
        "today",
        "time_ns",
        "incr",
        "nextval",
    }
)
#: Answers that are a counter's next value.
_COUNTERS = frozenset({"incr", "nextval"})
_A_FILE = re.compile(r"\.(pdf|csv|xlsx?|json|zip|txt|xml|html|log)\b", re.IGNORECASE)


def _code_parts(node: ast.AST, prefix: re.Pattern) -> list[ast.AST] | None:
    """The values written behind a code's letters, if this writes a code."""
    if isinstance(node, ast.JoinedStr) and node.values:
        head = _text(node.values[0])
        texts = "".join(_text(v) or "" for v in node.values)
        # A code has no spaces; a sentence that starts like one does.
        if (
            head
            and prefix.search(head)
            and not _A_FILE.search(texts)
            and not any(c.isspace() for c in texts)
        ):
            return [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
        head = _text(node.left)
        if head and prefix.search(head) and not _A_FILE.search(head):
            return [node.right]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        head = _text(node.func.value)
        if node.func.attr == "format" and head and prefix.search(head):
            return [*node.args, *(k.value for k in node.keywords)]
    return None


def _cuts_id_into_code(node: ast.stmt, prefix: re.Pattern) -> bool:
    """A code's letters and a piece of a row's id behind them, written somewhere."""
    # "#RCP-" is a code too.
    marked = re.compile(prefix.pattern.replace("^", "^#?", 1), prefix.flags)
    own = list(_own(node))
    held, drawn, ids = cuts.assigned(own, _MADE_HERE)
    for inner in own:
        values = _code_parts(inner, marked) or ()
        if not any(cuts.is_cut(value, held, drawn, ids) for value in values):
            continue
        if cuts.only_looked_up(node, inner):
            continue
        return True
    return False


def _writes_code(node: ast.stmt, counting: Counting) -> bool:
    """A code's letters and a number counted here, filled with zeros, or cut from
    a row's id.

    A value drawn by chance or clock, or a whole id, counts nothing: it is for
    the column check to judge where it lands."""
    if not counting.code_prefix:
        return False
    if _cuts_id_into_code(node, counting.code_prefix):
        return True
    made = set(_held(node)[2])
    for inner in _own(node):
        if isinstance(inner, ast.AugAssign) and _adds_to(inner) is not None:
            made.add(_dotted(inner.target))
        elif isinstance(inner, ast.Assign) and any(
            isinstance(p, ast.Call) and _last(p) in _COUNTERS
            for p in ast.walk(inner.value)
        ):
            made.update(_dotted(t) for t in inner.targets if isinstance(t, ast.Name))
    for inner in _own(node):
        for value in _code_parts(inner, counting.code_prefix) or ():
            for part in ast.walk(value):
                if (
                    any(True for _ in _padded(part))
                    or (isinstance(part, ast.Call) and _last(part) in _COUNTERS)
                    or (
                        isinstance(part, ast.Name | ast.Attribute)
                        and _dotted(part) in made
                    )
                ):
                    return True
    # `f"INV-{row.id:06d}"`: the zeros are on the field's format.
    return any(
        _code_parts(inner, counting.code_prefix) is not None
        and any(True for v in ast.walk(inner) for _ in _padded(v))
        for inner in _own(node)
    )


def _makes_serial(node: ast.stmt, counting: Counting = Counting()) -> bool:
    """Whether this code works out the next number itself and writes it out.

    A count, a highest value or a counter has one added to it, and the result is
    written with leading zeros; or one of the forms ``Counting`` tells. Names
    like ``_generate_code`` say nothing; this does not depend on them.
    """
    # A sequence that numbers versions is no document's.
    name = getattr(node, "name", "")
    if (
        counting.sequence
        and not (counting.step_name and counting.step_name.search(name))
        and any(counting.sequence.search(_text(i) or "") for i in _own(node))
    ):
        return True
    # Only a function's own body: a file's statements are read with it.
    if (
        _one_more(node, counting)
        or _moves_counter(node, counting)
        or _writes_code(node, counting)
        or (
            counting.sql
            and any(counting.sql.search(_text(i) or "") for i in _own(node))
        )
    ):
        return True
    raised: set[str] = set()
    written: list[ast.AST] = []
    for inner in _own(node):
        written.extend(_padded(inner))
        if isinstance(inner, ast.AugAssign) and _adds_one(
            ast.BinOp(inner.target, inner.op, inner.value)
        ):
            raised.add(_dotted(inner.target))
        elif isinstance(inner, ast.Assign) and _adds_one(inner.value):
            raised.update(_dotted(target) for target in inner.targets)
        elif isinstance(inner, ast.For | ast.comprehension):
            over = inner.iter
            if (
                isinstance(over, ast.Call)
                and _dotted(over.func) == "range"
                and over.args
                and _adds_one(over.args[0])
            ):
                raised.add(_dotted(inner.target))
    return any(
        _adds_one(value) or raised & {_dotted(part) for part in ast.walk(value)}
        for value in written
    )


@dataclass(frozen=True)
class Signature:
    """One job's signature, compiled for one app."""

    tables: re.Pattern | None
    #: The app's Python names for those tables.
    classes: frozenset[str]
    libraries: tuple[str, ...]
    defines: re.Pattern | None
    calls: re.Pattern | None
    routes: re.Pattern | None
    strings: re.Pattern | None
    #: Code that works out the next number itself counts.
    serials: bool = False
    #: Modules a function may ask and still be no maker, and the app's list.
    delegates: tuple[str, ...] = ()
    declaration: str = ""
    #: Names that end in a step within one record.
    steps: re.Pattern | None = None
    #: A name that only says numbering where the file has to do with it.
    loose: re.Pattern | None = None
    files: re.Pattern | None = None
    #: The Exports job's further questions.
    exports: exports.Exports | None = None

    @classmethod
    def read(cls, raw: dict, declared: set[tuple[str, str]]) -> Signature:
        def compiled(key: str) -> re.Pattern | None:
            return re.compile(raw[key]) if key in raw else None

        tables = compiled("tables")
        return cls(
            tables,
            frozenset(n for n, t in declared if tables and tables.search(t)),
            tuple(raw.get("imports", ())),
            compiled("defines"),
            compiled("calls"),
            compiled("routes"),
            compiled("strings"),
            raw.get("serials", False),
            tuple(raw.get("delegates", ())),
            raw.get("declaration", ""),
            compiled("steps"),
            compiled("loose"),
            exports=exports.Exports.read(raw) if "writers" in raw else None,
        )

    def is_library(self, name: str) -> bool:
        return any(name == p or name.startswith(p + ".") for p in self.libraries)


def _bindings(tree: ast.Module, path: str) -> dict[str, str]:
    """Local name to the dotted thing it was imported as."""
    found: dict[str, str] = {}
    parts = _module_name(path).split(".")
    if path.endswith("__init__.py"):
        parts.append("")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                found[local] = alias.name if alias.asname else local
        elif isinstance(node, ast.ImportFrom):
            base = parts[: -node.level] if node.level else []
            base = ".".join([*base, *([node.module] if node.module else [])])
            for alias in node.names:
                found[alias.asname or alias.name] = f"{base}.{alias.name}"
    return found


def _span(node: ast.stmt) -> frozenset[int]:
    first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))])
    return frozenset(range(first, (node.end_lineno or node.lineno) + 1))


def _own(node: ast.AST) -> Iterator[ast.AST]:
    """The node and what is in it, short of the definitions nested in it."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, _DEFINITION):
            yield from _own(child)


def _nested(node: ast.AST) -> Iterator[ast.stmt]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _DEFINITION):
            yield child
        else:
            yield from _nested(child)


def _names(node: ast.stmt) -> list[str]:
    if isinstance(node, _DEFINITION):
        return [node.name]
    if isinstance(node, ast.Assign | ast.AnnAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [name for t in targets if (name := _dotted(t))]
    return []


@dataclass(frozen=True)
class Node:
    """A definition or statement, read once: what it is and what is in it,
    short of the definitions nested in it."""

    names: tuple[str, ...]
    span: frozenset[int]
    decorators: tuple[str, ...]
    #: Tables it declares under its own name.
    tables: tuple[str, ...]
    loaded: frozenset[str]
    #: (dotted name, first literal argument, names among the arguments).
    calls: tuple[tuple[str, str | None, frozenset[str]], ...]
    texts: tuple[str, ...]
    #: Tables its raw SQL writes.
    sql_writes: tuple[str, ...]
    nested: tuple[Node, ...]
    definition: str
    serial: bool = False
    #: The function or class itself.
    function: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None = None
    statement: ast.stmt | None = None


def _node(node: ast.stmt, counting: Counting) -> Node:
    loaded: set[str] = set()
    calls = []
    texts = []
    for inner in _own(node):
        if isinstance(inner, ast.Name):
            loaded.add(inner.id)
        elif isinstance(inner, ast.Call):
            calls.append(
                (
                    _dotted(inner.func),
                    _text(inner.args[0]) if inner.args else None,
                    frozenset(
                        n.id
                        for argument in inner.args
                        for n in ast.walk(argument)
                        if isinstance(n, ast.Name)
                    ),
                )
            )
        elif (text := _text(inner)) is not None:
            texts.append(text)
    tables: tuple[str, ...] = ()
    if isinstance(node, ast.ClassDef | ast.Assign):
        tree = ast.Module(body=[node], type_ignores=[])
        tables = tuple(
            table
            for name, table in _table_names(tree)
            if isinstance(node, ast.Assign) or name == node.name
        )
    return Node(
        tuple(_names(node)),
        _span(node),
        tuple(
            _dotted(getattr(d, "func", d)) for d in getattr(node, "decorator_list", ())
        ),
        tables,
        frozenset(loaded),
        tuple(calls),
        tuple(texts),
        tuple(found.lower() for text in texts for found in _SQL_WRITE.findall(text)),
        tuple(_node(child, counting) for child in _nested(node)),
        node.name if isinstance(node, _DEFINITION) else "",
        # A class holds its methods; each is judged by itself.
        _makes_serial(node, counting) if not isinstance(node, ast.ClassDef) else False,
        node if isinstance(node, _DEFINITION) else None,
        node,
    )


_BUILDS = (ast.Add, ast.Sub, ast.Mult, ast.Mod)
_WRITERS = _WRITES | {"add", "add_all", "merge", "commit", "flush", "bulk_save_objects"}
_MAKERS = frozenset(
    {
        "format", "join", "zfill", "rjust", "ljust", "uuid1", "uuid4", "token_hex",
        "token_urlsafe", "randint", "randbelow", "randrange", "choice", "choices",
        "now", "utcnow", "today", "time", "time_ns", "incr", "nextval", "next_value",
    }
)  # fmt: skip
_PLAIN = frozenset({"frozenset", "set", "tuple", "list", "sorted", "dict", "str"})
_STATEMENT_SQL = re.compile(
    r"\b(insert\s+into|update\s+\w|delete\s+from|nextval|max\s*\(|count\s*\()", re.I
)


def _root(node: ast.AST) -> str:
    """The first name of `a.b(c).d[0]`."""
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute | ast.Subscript | ast.Await):
            node = node.value
        else:
            return node.id if isinstance(node, ast.Name) else ""


_Function = ast.FunctionDef | ast.AsyncFunctionDef
_LOCKS = frozenset({"hashtext", "pg_advisory_xact_lock", "pg_advisory_lock"})
_SQL_CHANGES = re.compile(
    r"\b(insert\s+into|update\s+\w|delete\s+from|nextval)\b", re.I
)


@dataclass(frozen=True)
class Asking:
    """What one file's names lead to: the Starter module, or app functions that
    only ask it, or that change nothing."""

    module: str
    bound: dict[str, str]
    delegates: tuple[str, ...]
    declaration: str
    asks: frozenset[str] | set[str] = frozenset()
    inert: frozenset[str] | set[str] = frozenset()
    tree: ast.Module | None = None
    media: frozenset[str] = frozenset()

    def kind(self, func: ast.AST) -> str:
        first, _, rest = _dotted(func).partition(".")
        if not first:
            return ""
        base = self.bound.get(first, f"{self.module}.{first}")
        full = f"{base}.{rest}" if rest else base
        if full in self.asks or any(
            full == d or full.startswith(d + ".") for d in self.delegates
        ):
            return "asks"
        return "inert" if full in self.inert else ""

    def answers(self, node: ast.AST, names: set[str]) -> bool:
        """Whether the value is what the module gave: `allocate(..).number`."""
        while True:
            if isinstance(node, ast.Call):
                if self.kind(node.func) == "asks":
                    return True
                node = node.func
            elif isinstance(node, ast.Attribute | ast.Subscript | ast.Await):
                node = node.value
            else:
                return isinstance(node, ast.Name) and (
                    node.id in names or self.kind(node) == "asks"
                )


def _nodes(function: ast.AST) -> list[ast.AST]:
    return [n for statement in function.body for n in ast.walk(statement)]  # type: ignore[attr-defined]


def _kept_arguments(function: ast.AST) -> set[int]:
    """`self.x = x` in a constructor: what was handed in, kept."""
    if getattr(function, "name", "") != "__init__":
        return set()
    given = {
        a.arg
        for a in ast.walk(function.args)  # type: ignore[attr-defined]
        if isinstance(a, ast.arg)
    }
    return {
        id(n)
        for n in _nodes(function)
        if isinstance(n, ast.Assign)
        and isinstance(n.value, ast.Name)
        and n.value.id in given
        and all(_root(t) == "self" for t in n.targets)
    }


def _clean(function: ast.AST, asking: Asking) -> bool:
    """Whether a function makes no value and changes nothing itself: nothing is
    added up, written into a text, drawn by chance or stored, and no code of the
    app is run for its effect unless that only asks or changes nothing."""
    body = _nodes(function)
    kept = _kept_arguments(function)
    harmless: set[int] = set()
    for n in body:
        if not isinstance(n, ast.Call):
            continue
        if _last(n) in _LOCKS:
            harmless.update(id(p) for p in ast.walk(n))
        elif asking.kind(n.func) == "asks":
            # A key handed to the module so that a retry is one call.
            for keyword in n.keywords:
                inner = [p for p in ast.walk(keyword.value) if isinstance(p, ast.Call)]
                if keyword.arg == "idempotency_key" and all(
                    _last(c) in {"uuid4", "str"} for c in inner
                ):
                    harmless.update(id(p) for p in ast.walk(keyword.value))
    for n in body:
        if id(n) in harmless or id(n) in kept:
            continue
        if isinstance(n, ast.Yield | ast.YieldFrom | ast.AugAssign) or (
            isinstance(n, ast.BinOp) and isinstance(n.op, _BUILDS)
        ):
            return False
        if isinstance(n, ast.JoinedStr) and any(
            isinstance(v, ast.FormattedValue) for v in n.values
        ):
            return False
        if isinstance(n, ast.Call):
            last = _last(n)
            if last in _MAKERS or _aggregate(n, set()):
                return False
            if last in _WRITERS and not asking.answers(n, set()) and last != "set":
                return False
        if isinstance(n, ast.Assign | ast.AnnAssign):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            if any(isinstance(t, ast.Attribute | ast.Subscript) for t in targets):
                return False
        if _STATEMENT_SQL.search(_text(n) or ""):
            return False
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call):
            # A bare call is run for its effect: asking, or a locking read.
            call = n.value
            read = _last(call) in {"execute", "scalar", "scalars"} and all(
                _root(a) == "select" for a in call.args
            )
            if not asking.kind(call.func) and not (read and call.args):
                return False
    return True


def _asks(function: ast.AST, asking: Asking) -> tuple[bool, bool]:
    """(returns only what it was given by the module or the list, refers to
    either) for a function that is clean."""
    body = _nodes(function)
    reads_list = asking.declaration != "" and any(
        _text(n) == asking.declaration for n in body
    )
    refers = reads_list or any(
        (isinstance(n, ast.Call) and asking.kind(n.func) == "asks")
        or (isinstance(n, ast.Name) and asking.kind(n) == "asks")
        for n in body
    )
    given: set[str] = set()
    listed: set[str] = set()
    other: set[str] = set()
    for _ in range(3):
        for n in body:
            targets, value = [], None
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, ast.comprehension):
                targets, value = [n.target], n.iter
            if value is None:
                continue
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if reads_list and any(
                _text(p) == asking.declaration
                or (isinstance(p, ast.Name) and p.id in listed)
                for p in ast.walk(value)
            ):
                listed |= names
            elif asking.answers(value, given):
                given |= names
            elif not (isinstance(value, ast.Constant) and value.value is None):
                other |= names
    # A name the module filled and something else filled too is not the module's.
    given -= other

    def returned(value: ast.AST) -> bool | None:
        """True: from the module or list. None: neutral. False: from elsewhere."""
        if isinstance(value, ast.Constant) and value.value is None:
            return None
        if isinstance(value, ast.BoolOp | ast.IfExp):
            parts = (
                value.values
                if isinstance(value, ast.BoolOp)
                else [value.body, value.orelse]
            )
            answers = [returned(p) for p in parts]
            if False in answers:
                return False
            return True if True in answers else None
        # What the constructor was given.
        if isinstance(value, ast.Attribute) and _root(value) == "self":
            return None
        if asking.answers(value, given):
            return True
        parts = list(ast.walk(value))
        return any(isinstance(p, ast.Name) and p.id in listed for p in parts) and all(
            _last(p) in _PLAIN or _root(p) in listed
            for p in parts
            if isinstance(p, ast.Call)
        )

    fine = all(
        returned(n.value) is not False
        for n in body
        if isinstance(n, ast.Return) and n.value is not None
    )
    return fine, refers


def _only_asks(node: ast.AST, asking: Asking) -> bool:
    """Whether a function, or a class through all its methods, only asks."""
    if isinstance(node, ast.ClassDef):
        methods = [n for n in node.body if isinstance(n, _Function)]
        if any(
            not isinstance(n, _Function | ast.Expr | ast.AnnAssign | ast.Pass)
            for n in node.body
        ):
            return False
    else:
        methods = [node]
    refers = False
    for method in methods:
        if not _clean(method, asking):
            return False
        fine, here = _asks(method, asking)
        if not fine:
            return False
        refers |= here
    return refers


def _harmless(node: ast.AST) -> bool:
    """Whether a function hands nothing out that it made: no text built, nothing
    drawn by chance, stored or taken from a sequence, no clock returned."""
    for n in ast.walk(node):
        if isinstance(n, ast.JoinedStr) and any(
            isinstance(v, ast.FormattedValue) for v in n.values
        ):
            return False
        if isinstance(n, ast.BinOp) and (
            isinstance(n.op, ast.Mod | ast.Add)
            and any(_text(side) is not None for side in (n.left, n.right))
        ):
            return False
        if isinstance(n, ast.Call):
            last = _last(n)
            if (
                last == "join"
                and isinstance(n.func, ast.Attribute)
                and _text(n.func.value) is not None
            ):
                return False
            if last in {"format", "zfill", "rjust", "ljust"}:
                return False
            if last in _MADE_HERE - {"now", "utcnow", "today", "time_ns"}:
                return False
            if last in _WRITERS:
                return False
        if isinstance(n, ast.AugAssign) and not isinstance(n.target, ast.Name):
            return False
        if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Attribute) for t in n.targets
        ):
            return False
        if isinstance(n, ast.Return) and n.value is not None:
            if any(
                isinstance(p, ast.Call) and _last(p) in _MADE_HERE
                for p in ast.walk(n.value)
            ):
                return False
        if _SQL_CHANGES.search(_text(n) or ""):
            return False
    return True


def _exempt(node: Node, signature: Signature, asking: Asking, numbered: bool) -> bool:
    """A name alone does not make it: see what the code does."""
    function = node.function
    if not signature.delegates or function is None or node.serial:
        return False
    if _only_asks(function, asking):
        return True
    if isinstance(function, ast.ClassDef) or not _harmless(function):
        return False
    name = function.name
    if signature.steps and signature.steps.search(name):
        return True
    return bool(signature.loose and signature.loose.search(name)) and not numbered


def _matches(
    node: Node,
    signature: Signature,
    libraries: set[str],
    asking: Asking,
    numbered: bool,
) -> bool:
    """Whether the definition or statement is itself part of the mechanism."""
    more = signature.exports
    here = (
        exports.Module("", asking.module, asking.bound, asking.tree, asking.media)
        if more
        else None
    )
    if signature.defines and any(signature.defines.search(n) for n in node.names):
        if not _exempt(node, signature, asking, numbered) and not (
            more
            and here
            and (
                more.proven(node.function, here)
                or more.prints_only(node.function, node.names, here)
            )
        ):
            return True
    if more and here and node.statement is not None:
        # A class is judged by its methods and by what it declares; the rest by
        # what is its own.
        if isinstance(node.function, ast.ClassDef):
            if more.declares(node.function, here):
                return True
        elif more.writes(
            "own", lambda: list(_own(node.statement)), node.statement, here
        ):
            return True
    if signature.calls and any(signature.calls.search(d) for d in node.decorators):
        return True
    if signature.tables and any(signature.tables.search(t) for t in node.tables):
        return True
    if libraries & node.loaded:
        return True
    for called, first, arguments in node.calls:
        last = called.rsplit(".", 1)[-1]
        if signature.calls and signature.calls.search(called):
            return True
        if (
            signature.routes
            and last in _ROUTE
            and first
            and first.startswith("/")
            and signature.routes.search(first)
        ):
            return True
        if last in signature.classes:
            return True
        if last in _WRITES and signature.classes & {*called.split("."), *arguments}:
            return True
    if signature.strings and any(signature.strings.search(t) for t in node.texts):
        return True
    return bool(
        signature.tables and any(signature.tables.search(t) for t in node.sql_writes)
    )


def _measure(
    node: Node,
    signature: Signature,
    libraries: set[str],
    path: str,
    asking: Asking,
    numbered: bool,
) -> tuple[set[int], set[str]]:
    """(counted lines, dotted names of the matching definitions) within node."""
    if _matches(node, signature, libraries, asking, numbered):
        return set(node.span), {f"{path}{n}" for n in node.names}
    # A function that makes its own number inside other work counts as it
    # stands; calling it is calling that work, not the mechanism.
    if signature.serials and node.serial:
        return set(node.span), set()
    lines: set[int] = set()
    names: set[str] = set()
    inside = f"{path}{node.definition}." if node.definition else path
    for child in node.nested:
        found, defined = _measure(child, signature, libraries, inside, asking, numbered)
        lines |= found
        names |= defined
    return lines, names


def _neutral(node: ast.stmt) -> bool:
    """A statement that says nothing about what the file is for."""
    if isinstance(node, ast.Import | ast.ImportFrom):
        return True
    if isinstance(node, ast.Expr):
        return isinstance(node.value, ast.Constant)
    if isinstance(node, ast.If):
        return "TYPE_CHECKING" in ast.dump(node.test) or "__name__" in ast.dump(
            node.test
        )
    return bool(set(_names(node)) & {"__all__", "logger"})


@dataclass(frozen=True)
class Found:
    #: Counted line numbers, and whether that is the whole file.
    lines: frozenset[int]
    whole: bool
    #: Dotted names, within the file, of what is defined here.
    names: frozenset[str]


@dataclass(frozen=True)
class Source:
    """A module read once for every job."""

    path: str
    name: str
    lines: int
    #: Local name to what it was imported as.
    bound: dict[str, str]
    #: The statements that say what the file is for, and every name in each.
    body: tuple[Node, ...]
    loaded: tuple[frozenset[str], ...]
    #: Every top-level name.
    top: frozenset[str]
    tree: ast.Module
    prefixes: tuple[str, ...]
    #: (line, dotted name) of everything read, annotations and imports aside.
    reads: tuple[tuple[int, str], ...]


def _source(module: Module, counting: Counting) -> Source:
    tree = module.tree or ast.Module(body=[], type_ignores=[])
    body = [node for node in tree.body if not _neutral(node)]
    return Source(
        module.path,
        _module_name(module.path),
        module.lines,
        _bindings(tree, module.path),
        tuple(_node(node, counting) for node in body),
        tuple(
            frozenset(n.id for n in ast.walk(node) if isinstance(n, ast.Name))
            for node in body
        ),
        frozenset(n for node in tree.body for n in _names(node)),
        tree,
        tuple(
            prefix
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and _dotted(call.func).rsplit(".", 1)[-1] == "APIRouter"
            for k in call.keywords
            if k.arg == "prefix" and (prefix := _text(k.value))
        ),
        tuple(_loads(tree)),
    )


def _definitions(
    source: Source,
    signature: Signature,
    shared: set[str],
    asking: Asking,
    numbered: bool,
) -> Found:
    """``shared``: the names other files of the app import from this one."""
    libraries = {
        local for local, dotted in source.bound.items() if signature.is_library(dotted)
    }
    body = source.body
    measured = [
        _measure(node, signature, libraries, "", asking, numbered) for node in body
    ]
    full = {
        i
        for i, node in enumerate(body)
        if _matches(node, signature, libraries, asking, numbered)
    }
    every = frozenset(range(1, source.lines + 1))
    routed = bool(
        signature.routes
        and any(signature.routes.search(prefix) for prefix in source.prefixes)
    )
    loads = source.loaded
    # A helper only the mechanism uses is part of it.
    helpers: set[int] = set()
    while more := {
        i
        for i, node in enumerate(body)
        if i not in full | helpers
        and not measured[i][0]
        and (names := node.names)
        and all(n.startswith("_") or n not in shared for n in names)
        and (users := {j for j in range(len(body)) if j != i and loads[j] & {*names}})
        and users <= full | helpers
    }:
        helpers |= more
    names = {n for _, defined in measured for n in defined}
    names.update(n for i in helpers for n in body[i].names)
    whole = routed or (bool(full) and len(full | helpers) == len(body))
    if whole:
        names.update(n for node in body for n in node.names)
        return Found(every, True, frozenset(names))
    lines = {line for found, _ in measured for line in found}
    lines.update(line for i in helpers for line in body[i].span)
    return Found(frozenset(lines), False, frozenset(names))


def _loads(node: ast.AST) -> Iterator[tuple[int, str]]:
    """(line, dotted name) of every name read, annotations and imports aside."""
    if isinstance(node, ast.Name | ast.Attribute) and (dotted := _dotted(node)):
        if isinstance(node.ctx, ast.Load):
            yield node.lineno, dotted
        return
    for field, value in ast.iter_fields(node):
        if field in ("annotation", "returns"):
            continue
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST) and not isinstance(
                child, ast.Import | ast.ImportFrom
            ):
                yield from _loads(child)


def _places(
    source: Source, here: Found, defined: set[str], reexports: dict[str, str]
) -> int:
    """How many places in this file use what the app's mechanism defines.

    ``defined`` holds ``module.name`` of every definition in the app.
    """
    if here.whole:
        return 0
    bound = dict(source.bound)
    for name in here.names:
        first = name.split(".")[0]
        bound.setdefault(first, f"{source.name}.{first}")

    def resolve(dotted: str) -> bool:
        # Bounded: a name re-exported through more steps than this is not followed.
        for _ in range(8):
            parts = dotted.split(".")
            # The thing named, or something it is part of, is a definition.
            if any(
                ".".join(parts[:end]) in defined for end in range(2, len(parts) + 1)
            ):
                return True
            for end in range(len(parts), 1, -1):
                if target := reexports.get(".".join(parts[:end])):
                    dotted = ".".join([target, *parts[end:]])
                    break
        return False

    count = 0
    for line, dotted in source.reads:
        if line in here.lines:
            continue
        first, _, rest = dotted.partition(".")
        if first in bound and resolve(f"{bound[first]}.{rest}".rstrip(".")):
            count += 1
    return count


def _without_tables(source: Source, present: set[str]) -> Source:
    """The source with declarations of tables the database lacks left out."""

    def keep(node: Node) -> Node:
        return replace(
            node,
            tables=tuple(t for t in node.tables if t in present),
            nested=tuple(map(keep, node.nested)),
        )

    return replace(source, body=tuple(map(keep, source.body)))


def _links(facts: list[Facts]) -> tuple[dict, dict]:
    """Which app files import which: (path to importers, path to imported)."""
    by_module = {f.name: f.path for f in facts}
    importers: dict[str, set[str]] = {f.path: set() for f in facts}
    imported: dict[str, set[str]] = {f.path: set() for f in facts}
    for f in facts:
        for name in f.imports:
            # `from a.b import C` names a.b.C: then the module is a.b.
            target = by_module.get(name) or by_module.get(name.rsplit(".", 1)[0])
            if target and target != f.path:
                importers[target].add(f.path)
                imported[f.path].add(target)
    return importers, imported


def _helps(
    facts: Facts, importers: dict, imported: dict, counted: set[str], named: set[str]
) -> bool:
    """A name-matched file that belongs to the mechanism without showing it.

    Imported by it (and by nothing outside the job's own name), or the package
    index of it.
    """
    users = importers[facts.path]
    if users & counted and users <= counted | named:
        return True
    parts = imported[facts.path]
    return facts.index and bool(parts) and parts <= counted


def _packaged(maybe: set[str], counted: set[str], named: re.Pattern) -> set[str]:
    """Name-matched files in a package named for the job that holds it.

    The source root (first part) is never such a package.
    """

    def packages(path: str) -> set[str]:
        parts = path.split("/")[:-1]
        return {
            "/".join(parts[: end + 1])
            for end in range(1, len(parts))
            if named.search(parts[end] + "/")
        }

    holding = set().union(*(packages(path) for path in counted))
    return {path for path in maybe if packages(path) & holding}


@dataclass(frozen=True)
class Holding:
    #: (path, counted lines) of every file with a definition.
    files: tuple[tuple[str, frozenset[int]], ...]
    #: (path, places) of every file that still calls the mechanism.
    callers: tuple[tuple[str, int], ...]


_MIGRATIONS = frozenset({"migrations", "alembic"})


def _named_modules(text: str) -> tuple[str, str, str]:
    """What a text may name a module by: itself, "module:function" and
    "module.function"."""
    return text, text.partition(":")[0], text.rpartition(".")[0]


def _project_scripts(root: Path) -> Iterator[str]:
    """Modules that pyproject.toml runs."""
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return
    project = data.get("project", {})
    poetry = data.get("tool", {}).get("poetry", {})
    tables = [project.get("scripts", {}), project.get("gui-scripts", {})]
    tables += [*project.get("entry-points", {}).values(), poetry.get("scripts", {})]
    for table in tables:
        for target in table.values():
            if isinstance(target, str):
                yield from _named_modules(target)


def _only_migrations_use(app: App, modules: list[Module]) -> set[str]:
    """Paths of app files that migrations import and nothing else does: they are
    part of the migrations, wherever they are kept."""
    names = {_module_name(m.path): m for m in modules}
    used: dict[str, set[bool]] = {}
    mentioned: set[str] = set()
    for path in app.root.rglob("*.py"):
        parts = path.relative_to(app.root).parts
        if any(p.startswith(".") or p in {"tests", "node_modules"} for p in parts):
            continue
        name = path.relative_to(app.root).as_posix()
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        migration = bool(_MIGRATIONS & set(parts))
        imported = [
            alias.name
            for n in ast.walk(tree)
            if isinstance(n, ast.Import)
            for alias in n.names
        ]
        for dotted in [*_bindings(tree, name).values(), *imported]:
            for target in (dotted, dotted.rpartition(".")[0]):
                if target in names and names[target].path != name:
                    used.setdefault(target, set()).add(migration)
        mentioned.update(
            t
            for n in ast.walk(tree)
            if (text := _text(n)) is not None
            for t in _named_modules(text)
            if t in names
        )
    mentioned.update(t for t in _project_scripts(app.root) if t in names)
    return {
        names[target].path
        for target, by in used.items()
        if by == {True}
        and target not in mentioned
        and "__main__" not in names[target].text
    }


def _askers(sources: list[Source], delegates: tuple[str, ...], declaration: str):
    """(app functions that only ask, app functions that change nothing), by
    dotted name, followed through one another."""
    functions = [
        (f"{source.name}.{node.function.name}", source, node.function)
        for source in sources
        for node in source.body
        if isinstance(node.function, _DEFINITION)
    ]
    asks: set[str] = set()
    inert: set[str] = set()
    for _ in range(6):
        before = len(asks) + len(inert)
        for name, source, function in functions:
            asking = Asking(
                source.name, source.bound, delegates, declaration, asks, inert
            )
            if isinstance(function, _Function) and _clean(function, asking):
                inert.add(name)
            if name not in asks and _only_asks(function, asking):
                asks.add(name)
        if len(asks) + len(inert) == before:
            break
    return asks, inert


def _export_modules(sources: list[Source]) -> list[exports.Module]:
    return [
        exports.Module(s.path, s.name, s.bound, s.tree, exports.media_names(s.tree))
        for s in sources
    ]


def export_modules(app: App) -> tuple[list[exports.Module], dict[str, str]]:
    """The app's modules and the names they pass on, for the questions that are
    not about lines: is the gate called, and who gives it columns."""
    modules = []
    for module in app.python:
        tree = module.tree or ast.Module(body=[], type_ignores=[])
        name = _module_name(module.path)
        modules.append(
            exports.Module(module.path, name, _bindings(tree, module.path), tree)
        )
    reexports = {
        f"{m.name}.{local}": dotted
        for m in modules
        for local, dotted in m.bound.items()
    }
    return modules, reexports


def _outside_writers(
    app: App, rules: dict, job: dict, more: exports.Exports
) -> dict[str, frozenset[int]]:
    """Writers beside the app's own code: scripts, and files made in the browser."""
    skip = set(rules["skip_dirs"]) | {"vendor"}
    found: dict[str, set[int]] = {}
    beside = _files(app.root, job.get("writer_roots", []), "*.py", skip)
    for path in [*beside, *sorted(app.root.glob("*.py"))]:
        module = _module(app.root, path)
        if module.tree is None:
            continue
        here = exports.Module(
            module.path,
            _module_name(module.path),
            _bindings(module.tree, module.path),
            module.tree,
            exports.media_names(module.tree),
        )
        for node in module.tree.body:
            if not _neutral(node) and more.writes(
                "all", lambda node=node: list(ast.walk(node)), node, here
            ):
                found.setdefault(module.path, set()).update(_span(node))
    listed = scripts.apart(app.root, rules, set(found))
    app.cache["scripts_that_write"] = sorted(listed)
    for path in listed:
        del found[path]
    if pattern := job.get("browser"):
        made = re.compile(pattern)
        roots = job.get("browser_roots", [])
        for kind in ("*.html", "*.js"):
            for path in _files(app.root, roots, kind, skip):
                if path.name.endswith(".min.js"):
                    continue
                text = path.read_text("utf-8", "replace")
                for match in made.finditer(text):
                    first = text.count("\n", 0, match.start()) + 1
                    last = text.count("\n", 0, match.end()) + 1
                    found.setdefault(
                        path.relative_to(app.root).as_posix(), set()
                    ).update(range(first, last + 1))
    return {path: frozenset(lines) for path, lines in found.items()}


def holders(app: App, rules: dict) -> dict[str, Holding]:
    """Job name to what counts for it."""
    modules = [
        module
        for module in app.python
        if not (module.path.endswith("__init__.py") and not module.text.strip())
    ]
    facts = [_facts(module) for module in modules]
    # A table the migrated database no longer has is nobody's mechanism.
    columns = app.cache.get("columns")
    present = {c["table"] for c in columns} if columns else None  # type: ignore[attr-defined]
    declared = {
        (name, table)
        for module in modules
        if module.tree
        for name, table in _table_names(module.tree)
        if present is None or table in present
    }
    patterns = {
        key: re.compile(job["signature"][raw])
        for job in rules["job"]
        if job["signature"].get("serials")
        for key, raw in (
            ("sql", "serial_sql"),
            ("counter", "counter"),
            ("code_prefix", "code_prefix"),
            ("step_name", "step_name"),
            ("sequence", "sequence_sql"),
        )
        if raw in job["signature"]
    }
    sources = [_source(module, Counting(**patterns)) for module in modules]
    if present is not None:
        sources = [_without_tables(source, present) for source in sources]
    migrations = _only_migrations_use(app, modules)
    by_path = {source.path: source for source in sources}
    shared: dict[str, set[str]] = {f.name: set() for f in facts}
    reexports: dict[str, str] = {}
    for source, f in zip(sources, facts, strict=True):
        for local, dotted in source.bound.items():
            owner, _, name = dotted.rpartition(".")
            if owner in shared and owner != f.name:
                shared[owner].add(name)
            reexports[f"{f.name}.{local}"] = dotted
    importers, imported = _links(facts)
    found: dict[str, Holding] = {}
    for job in rules["job"]:
        signature = Signature.read(job["signature"], declared)
        named = re.compile(job["files"])
        delegates, declaration = signature.delegates, signature.declaration
        asks, inert = (
            _askers(sources, delegates, declaration) if delegates else (set(), set())
        )
        more = signature.exports
        if more:
            more.reexports = reexports
            more.follow(_export_modules(sources))
        here = {}
        for source in sources:
            asking = Asking(
                source.name,
                source.bound,
                delegates,
                declaration,
                asks,
                inert,
                source.tree,
                exports.media_names(source.tree) if more else frozenset(),
            )
            # Whether the file has to do with numbering at all.
            numbered = bool(named.search(source.path.split("/", 1)[-1])) or any(
                any(t == d or t.startswith(d + ".") for d in delegates) or t in asks
                for t in source.bound.values()
            )
            here[source.path] = (
                Found(frozenset(), False, frozenset())
                if signature.serials and source.path in migrations
                else _definitions(
                    source, signature, shared[source.name], asking, numbered
                )
            )
        # The source root's own name is not evidence of anything.
        maybe = {f.path for f in facts if named.search(f.path.split("/", 1)[-1])}
        whole = {path for path, item in here.items() if item.whole}
        holding = {path for path, item in here.items() if item.lines}
        # A package named for the job holds it: its other files are part of it,
        # unless they declare tables that are not the mechanism's.
        for path in _packaged(maybe - whole, holding, named):
            f = next(f for f in facts if f.path == path)
            if not any(
                not (signature.tables and signature.tables.search(table))
                for table in f.declares
            ):
                whole.add(path)
        while helpers := {
            f.path
            for f in facts
            if f.path in maybe - whole
            and _helps(f, importers, imported, whole, maybe - whole)
        }:
            whole |= helpers
        for path in whole:
            if not here[path].whole:
                source = by_path[path]
                every = frozenset(range(1, source.lines + 1))
                here[path] = Found(every, True, source.top)
        defined = {f"{f.name}.{name}" for f in facts for name in here[f.path].names}
        calls = []
        for source in sources:
            if places := _places(source, here[source.path], defined, reexports):
                calls.append((source.path, places))
        files = {p: i.lines for p, i in here.items() if i.lines}
        if more:
            files |= _outside_writers(app, rules, job, more)
        if signature.serials and declaration:
            # An id cut short that is read as a number makes one.
            shown = cuts.in_app(app, rules["numbers"])
            for path, (numbered_lines, _) in shown.items():
                if numbered_lines:
                    files[path] = files.get(path, frozenset()) | numbered_lines
        found[job["name"]] = Holding(
            tuple(sorted(files.items())),
            tuple(sorted(calls)),
        )
    return found
