#!/usr/bin/env python3
"""A column asked of a model, or of a query row, has to be declared.

``Contact.is_active`` on a model whose column is ``active`` loads fine and fails
only when that line runs. Judged here, for every mapped class of this
repository:

* ``Model.name``, ``Model.__table__.c.name``, ``Model(name=...)``;
* ``row.name`` where ``row`` is known to be a row of a model: an annotated
  argument, ``db.get``, a ``select`` read through ``scalar``/``scalars``, a
  function that says what it returns, a relationship that says what it holds;
* a query row: ``for a, b in db.execute(select(...))`` takes as many names as
  were selected, ``row.name`` is one of the selected names, and what is
  unpacked is judged as what was selected.

A name belongs to a model when its class or a base declares it, or a module
gives it to the class (``Model.name = ...``, ``backref=``). A value whose kind
can't be told from the source isn't judged. A model with a base that can't be
read is reported, not passed. There is no list of exceptions.

    python scripts/model_columns.py [root]     every one, exit 1

The second line says what was judged and what could not be: arguments without
a kind (``Any``, ``object`` or none) that are read by a name some model has for a
column. It informs and never fails: one of them may still ask a column that
isn't there. Names filled from such an argument, or from a call that can't be
read (``for row in rows``), aren't counted, so "not judged" is the least there
is.

Source is read; nothing is run.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
FOLDERS: Final = ("app", "scripts", "tools")
_FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_COMPREHENSIONS: Final = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_SCOPES: Final = _FUNCTIONS + _COMPREHENSIONS
# Bases that give a class no columns of its own.
_ROOTS: Final = {"DeclarativeBase", "object"}
_GIVEN: Final = {"metadata", "registry", "_sa_instance_state"}
# A select keeps what it selects through these.
_KEEPS: Final = frozenset(
    "where filter filter_by order_by group_by having join outerjoin join_from "
    "select_from limit offset distinct with_for_update options execution_options "
    "correlate prefix_with".split()
)
_ROW_METHODS: Final = frozenset({"_mapping", "_asdict", "_fields", "_tuple", "_t", "t"})
_SEQUENCES: Final = frozenset(
    {"list", "List", "Sequence", "Iterable", "Iterator", "set", "frozenset"}
)

# What an expression is: None when the source doesn't say, else a tuple whose
# head is "module", "class", "model" (a row of it), "many", "stmt", "result",
# "row" or "column". Query items are (name or None, kind).
Kind = tuple[Any, ...] | None
Key = tuple[str, str]


def _modules(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    bases = [(p, p) for p in sorted(root.glob("packages/*/src"))]
    for base, folder in [*bases, *((root, root / name) for name in FOLDERS)]:
        for path in sorted(folder.rglob("*.py")):
            parts = list(path.relative_to(base).with_suffix("").parts)
            if "migrations" in parts:
                continue
            if parts[-1] == "__init__":
                parts.pop()
            found[".".join(parts)] = path
    return found


def _name_of(node: ast.expr) -> str:
    if isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _own(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a scope, with the scopes inside it but not their insides."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop(0)
        yield node
        if not isinstance(node, _SCOPES):
            stack[:0] = ast.iter_child_nodes(node)


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.modules = _modules(root)
        self.trees = {
            name: ast.parse(path.read_text(encoding="utf-8"))
            for name, path in self.modules.items()
        }
        self.top: dict[str, dict[str, Any]] = {
            name: self._bindings(name, tree.body) for name, tree in self.trees.items()
        }
        self.classes: dict[Key, ast.ClassDef] = {
            (module, name): bound
            for module, names in self.top.items()
            for name, bound in names.items()
            if isinstance(bound, ast.ClassDef)
        }
        self._declared: dict[Key, tuple[set[str], bool, list[str]]] = {}
        self.given: dict[Key, set[str]] = {}
        self._give()
        self.columns: set[str] = self._columns()
        #: Reads judged; arguments without a kind that are read; those reads.
        self.judged = 0
        self.loose: set[tuple[str, int, int]] = set()
        self.loose_reads = 0

    def _columns(self) -> set[str]:
        """Every name a mapped class has for a column or what it holds."""
        found: set[str] = set()
        for key, node in self.classes.items():
            if not self.declared(key)[1]:
                continue
            for statement in node.body:
                if isinstance(statement, ast.AnnAssign):
                    targets = [statement.target]
                elif isinstance(statement, ast.Assign) and isinstance(
                    statement.value, ast.Call
                ):
                    targets = statement.targets
                else:
                    continue
                found.update(
                    target.id
                    for target in targets
                    if isinstance(target, ast.Name) and not target.id.startswith("_")
                )
        return found

    def package(self, module: str) -> str:
        if self.modules[module].name == "__init__.py":
            return module
        return module.rpartition(".")[0]

    def imports(
        self, node: ast.AST, module: str
    ) -> Iterator[tuple[str, tuple[str, str]]]:
        """(local name, (module, name in it)); name is "" for a module."""
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    yield alias.asname, (alias.name, "")
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                parts = self.package(module).split(".")
                parts = parts[: len(parts) - node.level + 1]
                source = ".".join([*parts, *([source] if source else [])])
            for alias in node.names:
                whole = f"{source}.{alias.name}"
                target = (whole, "") if whole in self.modules else (source, alias.name)
                yield alias.asname or alias.name, target

    def _bindings(self, module: str, body: list[ast.stmt]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        stack: list[ast.AST] = list(body)
        while stack:
            node = stack.pop(0)
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                found[node.name] = node
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                found.update(self.imports(node, module))
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                stack[:0] = ast.iter_child_nodes(node)
            elif isinstance(node, ast.ExceptHandler):
                stack[:0] = node.body
        return found

    def resolve(self, module: str, name: str, seen: int = 0) -> Kind:
        """What ``name`` means at the top of ``module``."""
        bound = self.top.get(module, {}).get(name)
        if bound is None or seen > 20:
            return None
        if isinstance(bound, tuple):
            target, inner = bound
            if not inner:
                return ("module", target) if target in self.modules else None
            return self.resolve(target, inner, seen + 1)
        if isinstance(bound, ast.ClassDef):
            return ("class", (module, name))
        return ("function", module, bound)

    def named(self, module: str, node: ast.expr) -> Kind:
        """``Name`` or ``module.Name`` as written in ``module``."""
        if isinstance(node, ast.Name):
            return self.resolve(module, node.id)
        if isinstance(node, ast.Attribute):
            base = self.named(module, node.value)
            if base and base[0] == "module":
                return self.resolve(base[1], node.attr) or (
                    ("module", f"{base[1]}.{node.attr}")
                    if f"{base[1]}.{node.attr}" in self.modules
                    else None
                )
        return None

    def declared(self, key: Key) -> tuple[set[str], bool, list[str]]:
        """(names, is a mapped class, bases that can't be read)."""
        if key not in self._declared:
            self._declared[key] = (set(), False, [])
            module, _ = key
            node = self.classes[key]
            names: set[str] = set(self.given.get(key, ()))
            mapped = False
            unread: list[str] = []
            for statement in node.body:
                if isinstance(
                    statement,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
                ):
                    names.add(statement.name)
                for child in ast.walk(statement):
                    if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        names.add(child.id)
                    elif (
                        isinstance(child, ast.Attribute)
                        and isinstance(child.ctx, ast.Store)
                        and isinstance(child.value, ast.Name)
                        and child.value.id == "self"
                    ):
                        names.add(child.attr)
            if names & {"__tablename__", "__table__"}:
                mapped = True
            for base in node.bases:
                if _name_of(base) in _ROOTS | {"Generic", "Protocol"}:
                    continue
                kind = self.named(module, base)
                if kind and kind[0] == "class":
                    inherited, of_mapped, beyond = self.declared(kind[1])
                    names |= inherited
                    mapped = mapped or of_mapped
                    unread += beyond
                else:
                    unread.append(ast.unparse(base))
            self._declared[key] = (names, mapped, unread)
        return self._declared[key]

    def _give(self) -> None:
        """Names a module hands to a class: ``Model.x = ...`` and ``backref``."""
        for module, tree in self.trees.items():
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.ctx, ast.Store)
                    and not (
                        isinstance(node.value, ast.Name) and node.value.id == "self"
                    )
                ):
                    kind = self.named(module, node.value)
                    if kind and kind[0] == "class":
                        self.given.setdefault(kind[1], set()).add(node.attr)
        for key, node in self.classes.items():
            for call in ast.walk(node):
                if not (
                    isinstance(call, ast.Call) and _name_of(call.func) == "relationship"
                ):
                    continue
                for keyword in call.keywords:
                    value = keyword.value
                    if isinstance(value, ast.Call) and value.args:
                        value = value.args[0]
                    if keyword.arg != "backref" or not isinstance(value, ast.Constant):
                        continue
                    target = call.args[0] if call.args else None
                    if isinstance(target, ast.Constant):
                        target = ast.Name(str(target.value))
                    kind = self.named(key[0], target) if target else None
                    if kind and kind[0] == "class":
                        self.given.setdefault(kind[1], set()).add(str(value.value))

    def model(self, key: Key) -> set[str] | None:
        """The names of a mapped class; None when it isn't one to judge."""
        names, mapped, unread = self.declared(key)
        return names | _GIVEN if mapped and not unread else None

    def annotated(self, module: str, node: ast.expr | None) -> Kind:
        """The kind an annotation says."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        if node is None:
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            sides = [
                side
                for side in (node.left, node.right)
                if not (isinstance(side, ast.Constant) and side.value is None)
            ]
            return self.annotated(module, sides[0]) if len(sides) == 1 else None
        if isinstance(node, ast.Subscript):
            head = _name_of(node.value)
            inner = node.slice
            if head in {"Mapped", "Optional", "Annotated"}:
                if isinstance(inner, ast.Tuple):
                    inner = inner.elts[0]
                return self.annotated(module, inner)
            if head in _SEQUENCES:
                element = self.annotated(module, inner)
                return ("many", element) if element else None
            if head in {"tuple", "Tuple"} and isinstance(inner, ast.Tuple):
                if len(inner.elts) == 2 and isinstance(inner.elts[1], ast.Constant):
                    if inner.elts[1].value is Ellipsis:
                        element = self.annotated(module, inner.elts[0])
                        return ("many", element) if element else None
                return (
                    "row",
                    tuple((None, self.annotated(module, e)) for e in inner.elts),
                )
            return None
        kind = self.named(module, node)
        if kind and kind[0] == "class" and self.model(kind[1]) is not None:
            return ("model", kind[1])
        return None


class _Scope:
    def __init__(
        self,
        repository: Repository,
        module: str,
        node: ast.AST,
        outer: dict[str, Kind],
        owner: Key | None,
        loose: dict[str, tuple[str, int, int]] | None = None,
    ) -> None:
        self.repository = repository
        self.module = module
        self.node = node
        self.owner = owner
        self.env: dict[str, Kind] = dict(outer)
        #: Names that are an argument without a kind, here or around.
        self.loose: dict[str, tuple[str, int, int]] = dict(loose or {})

    # -- what an expression is ------------------------------------------

    def kind(self, node: ast.expr | None) -> Kind:
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.env[node.id]
            return self.repository.resolve(self.module, node.id)
        if isinstance(node, ast.Attribute):
            return self._attribute(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Await):
            return self.kind(node.value)
        if isinstance(node, ast.BoolOp):
            kinds = {self.kind(v) for v in node.values if not _empty(v)}
            return kinds.pop() if len(kinds) == 1 else None
        if isinstance(node, ast.IfExp):
            kinds = {self.kind(v) for v in (node.body, node.orelse) if not _empty(v)}
            return kinds.pop() if len(kinds) == 1 else None
        if isinstance(node, ast.Subscript):
            base = self.kind(node.value)
            index = node.slice
            if base and base[0] == "row" and isinstance(index, ast.Constant):
                if isinstance(index.value, int) and -len(base[1]) <= index.value < len(
                    base[1]
                ):
                    return base[1][index.value][1]
            if base and base[0] in {"many", "result"}:
                return base if isinstance(index, ast.Slice) else base[1]
        return None

    def _attribute(self, node: ast.Attribute) -> Kind:
        base = self.kind(node.value)
        if base is None:
            return None
        if base[0] == "module":
            return self.repository.named(self.module, node) or self.repository.resolve(
                base[1], node.attr
            )
        if base[0] == "class":
            return ("column", node.attr) if self.repository.model(base[1]) else None
        if base[0] == "row":
            return dict(base[1]).get(node.attr)
        if base[0] == "model":
            return self._held(base[1], node.attr)
        return None

    def _held(self, key: Key, name: str) -> Kind:
        """What a relationship of a model says it holds."""
        for statement in self.repository.classes[key].body:
            if (
                isinstance(statement, ast.AnnAssign)
                and isinstance(statement.target, ast.Name)
                and statement.target.id == name
            ):
                return self.repository.annotated(key[0], statement.annotation)
        return None

    def _call(self, node: ast.Call) -> Kind:
        name = _name_of(node.func)
        first = node.args[0] if node.args else None
        if name == "select":
            if not node.args or any(isinstance(a, ast.Starred) for a in node.args):
                return None
            return ("stmt", tuple(self._item(a) for a in node.args))
        if name == "aliased" and first is not None:
            kind = self.kind(first)
            return kind if kind and kind[0] == "class" else None
        if name in {"list", "sorted", "reversed", "tuple"} and first is not None:
            if isinstance(node.func, ast.Name):
                kind = self.kind(first)
                if kind and kind[0] in {"many", "result"}:
                    return kind
                return None
        if isinstance(node.func, ast.Attribute):
            # Asked once: a long chain of calls would otherwise double each step.
            base = self.kind(node.func.value)
            found = self._method(node, base)
            if found is not None:
                return found
            kind = (
                self.repository.resolve(base[1], node.func.attr)
                if base and base[0] == "module"
                else None
            )
        else:
            kind = self.kind(node.func)
        if kind and kind[0] == "class":
            return ("model", kind[1]) if self.repository.model(kind[1]) else None
        if kind and kind[0] == "function":
            return self.repository.annotated(kind[1], kind[2].returns)
        return None

    def _method(self, node: ast.Call, base: Kind) -> Kind:
        name = _name_of(node.func)
        if base and base[0] == "stmt":
            if name in _KEEPS:
                return base
            if name == "add_columns":
                return ("stmt", base[1] + tuple(self._item(a) for a in node.args))
            return None
        asks = name in {"get", "get_one", "scalar", "scalars", "execute"}
        first = self.kind(node.args[0]) if asks and node.args else None
        if name in {"get", "get_one"} and len(node.args) >= 2:
            if first and first[0] == "class" and self.repository.model(first[1]):
                return ("model", first[1])
        if name in {"scalar", "scalars", "execute"} and first and first[0] == "stmt":
            items = first[1]
            if name == "scalar":
                return items[0][1]
            if name == "scalars":
                return ("many", items[0][1])
            return ("result", ("row", items))
        if base and base[0] == "result":
            if name in {"all", "unique", "tuples", "fetchall"}:
                return base
            if name in {"first", "one", "one_or_none", "fetchone"}:
                return base[1]
            if name == "scalars":
                return ("many", base[1][1][0][1])
            if name in {"scalar", "scalar_one", "scalar_one_or_none"}:
                return base[1][1][0][1]
        if base and base[0] == "many":
            if name in {"all", "unique", "fetchall"}:
                return base
            if name in {"first", "one", "one_or_none"}:
                return base[1]
        return None

    def _item(self, node: ast.expr) -> tuple[str | None, Kind]:
        """(the name a selected thing has in the row, what it is)."""
        kind = self.kind(node)
        if kind and kind[0] == "class":
            if self.repository.model(kind[1]) is None:
                return None, None
            name = node.id if isinstance(node, ast.Name) else _name_of(node)
            return name, ("model", kind[1])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "label" and node.args:
                label = node.args[0]
                if isinstance(label, ast.Constant):
                    return str(label.value), None
                return None, None
            # ``func.count()`` is read back from a row as ``count``.
            if _name_of(node.func.value) == "func":
                return node.func.attr, None
        if kind and kind[0] == "column":
            return kind[1], None
        return None, None

    # -- what the names of a scope are ----------------------------------

    def elements(self, kind: Kind) -> Kind:
        if kind and kind[0] in {"many", "result"}:
            return kind[1]
        return None

    def bindings(self, node: ast.AST) -> Iterator[tuple[ast.expr, Kind]]:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    if len(target.elts) == len(node.value.elts):
                        for t, v in zip(target.elts, node.value.elts, strict=True):
                            yield t, self.kind(v)
                        continue
                if not _empty(node.value):
                    yield target, self.kind(node.value)
        elif isinstance(node, ast.AnnAssign):
            said = self.repository.annotated(self.module, node.annotation)
            yield node.target, said
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            source = node.iter
            if isinstance(source, ast.Call) and _name_of(source.func) == "enumerate":
                if isinstance(node.target, ast.Tuple) and len(node.target.elts) == 2:
                    inner = self.elements(self.kind(source.args[0]))
                    yield node.target.elts[0], None
                    yield node.target.elts[1], inner
                    return
            yield node.target, self.elements(self.kind(source))
        elif isinstance(node, ast.NamedExpr):
            yield node.target, self.kind(node.value)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            yield node.optional_vars, None

    def read(self) -> None:
        """One kind per name, from every binding; two kinds mean unknown."""
        node = self.node
        nodes = list(_own(node))
        if isinstance(node, _COMPREHENSIONS):
            nodes = [*node.generators, *nodes]
        local: set[str] = {
            n.id
            for n in nodes
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        arguments: dict[str, Kind] = {}
        if isinstance(node, _FUNCTIONS):
            spec = node.args
            every = [*spec.posonlyargs, *spec.args, *spec.kwonlyargs]
            every += [a for a in (spec.vararg, spec.kwarg) if a is not None]
            for index, arg in enumerate(every):
                said = self.repository.annotated(self.module, arg.annotation)
                if arg in (spec.vararg, spec.kwarg):
                    said = None
                if index == 0 and arg.arg == "self" and self.owner:
                    if self.repository.model(self.owner) is not None:
                        said = ("model", self.owner)
                arguments[arg.arg] = said
                if said is None and not (index == 0 and arg.arg in {"self", "cls"}):
                    if _says_nothing(arg.annotation):
                        self.loose[arg.arg] = (self.module, arg.lineno, arg.col_offset)
                        continue
                self.loose.pop(arg.arg, None)
        imported: dict[str, Kind] = {}
        for n in nodes:
            for name, (target, inner) in self.repository.imports(n, self.module):
                if inner:
                    imported[name] = self.repository.resolve(target, inner)
                elif target in self.repository.modules:
                    imported[name] = ("module", target)
        for name in local:
            self.env[name] = None
        for name in (local - set(arguments)) | set(imported):
            self.loose.pop(name, None)
        self.env.update(arguments)
        self.env.update(imported)
        for _ in range(4):
            found: dict[str, set[Kind]] = {}
            for n in nodes:
                for target, kind in self.bindings(n):
                    for name, value in _unpack(target, kind):
                        found.setdefault(name, set()).add(value)
            for name, kinds in found.items():
                if name in arguments:
                    kinds = kinds | {arguments[name]}
                self.env[name] = kinds.pop() if len(kinds) == 1 else None

    # -- the findings ---------------------------------------------------

    def _count(self, node: ast.Attribute, base: Kind) -> None:
        """What this read adds to the second line."""
        if base and base[0] in {"class", "model"}:
            self.repository.judged += self.repository.model(base[1]) is not None
        elif base and base[0] == "row":
            self.repository.judged += None not in [name for name, _ in base[1]]
        elif (
            base is None
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in self.loose
            and node.attr in self.repository.columns
        ):
            self.repository.loose.add(self.loose[node.value.id])
            self.repository.loose_reads += 1

    def judge(self, node: ast.AST) -> Iterator[tuple[int, str]]:
        repository = self.repository
        if isinstance(node, ast.Attribute) and not node.attr.startswith("__"):
            base = self.kind(node.value)
            self._count(node, base)
            table = _table_of(node.value)
            if table is not None:
                base = self.kind(table)
            if base and base[0] in {"class", "model"}:
                names = repository.model(base[1])
                if names is not None and node.attr not in names:
                    if table is None or node.attr not in {"keys", "get", "values"}:
                        yield node.lineno, f"{base[1][1]} has no {node.attr}"
            elif base and base[0] == "row":
                names = [name for name, _ in base[1]]
                if (
                    None not in names
                    and node.attr not in names
                    and node.attr not in _ROW_METHODS | {"count", "index"}
                ):
                    yield (
                        node.lineno,
                        f"a row of ({', '.join(map(str, names))}) has no {node.attr}",
                    )
        elif isinstance(node, ast.Call):
            kind = self.kind(node.func)
            if kind and kind[0] == "class":
                names = repository.model(kind[1])
                if names is not None and "__init__" not in names:
                    for keyword in node.keywords:
                        if keyword.arg and keyword.arg not in names:
                            yield node.lineno, f"{kind[1][1]} has no {keyword.arg}"
        for target, kind in self.bindings(node):
            if not (kind and kind[0] == "row" and isinstance(target, ast.Tuple)):
                continue
            if any(isinstance(t, ast.Starred) for t in target.elts):
                continue
            if len(target.elts) != len(kind[1]):
                yield (
                    target.lineno,
                    f"{len(target.elts)} names for a row of {len(kind[1])}",
                )


def _says_nothing(annotation: ast.expr | None) -> bool:
    """No annotation, ``Any`` or ``object``, alone or with None."""
    if annotation is None:
        return True
    if isinstance(annotation, ast.Constant):
        return str(annotation.value).split("|")[0].strip() in {"Any", "object"}
    if isinstance(annotation, ast.BinOp):
        return _says_nothing(annotation.left) and (
            isinstance(annotation.right, ast.Constant)
            and annotation.right.value is None
        )
    return _name_of(annotation) in {"Any", "object"}


def _empty(node: ast.expr) -> bool:
    """A stand-for-nothing that says no kind: None, (), [], {}."""
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, (ast.List, ast.Tuple)):
        return not node.elts
    return isinstance(node, ast.Dict) and not node.keys


def _table_of(node: ast.expr) -> ast.expr | None:
    """``Model`` in ``Model.__table__.c``."""
    if (
        isinstance(node, ast.Attribute)
        and node.attr in {"c", "columns"}
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "__table__"
    ):
        return node.value.value
    return None


def _unpack(target: ast.expr, kind: Kind) -> Iterator[tuple[str, Kind]]:
    if isinstance(target, ast.Name):
        yield target.id, kind
    elif isinstance(target, (ast.Tuple, ast.List)):
        items = kind[1] if kind and kind[0] == "row" else None
        if items is not None and len(items) != len(target.elts):
            items = None
        for index, inner in enumerate(target.elts):
            yield from _unpack(inner, items[index][1] if items else None)
    elif isinstance(target, ast.Starred):
        yield from _unpack(target.value, None)


def _walk(scope: _Scope) -> Iterator[tuple[int, str]]:
    scope.read()
    nodes = list(_own(scope.node))
    if isinstance(scope.node, _COMPREHENSIONS):
        nodes = [*scope.node.generators, *nodes]
    for node in nodes:
        yield from scope.judge(node)
        if isinstance(node, _SCOPES):
            yield from _walk(
                _Scope(
                    scope.repository,
                    scope.module,
                    node,
                    scope.env,
                    scope.owner,
                    scope.loose,
                )
            )
        elif isinstance(node, ast.ClassDef):
            key = (scope.module, node.name)
            owner = key if scope.repository.classes.get(key) is node else None
            # A class body's names aren't seen by its methods.
            for inner in _methods(node):
                yield from _walk(
                    _Scope(
                        scope.repository,
                        scope.module,
                        inner,
                        scope.env,
                        owner,
                        scope.loose,
                    )
                )


def _methods(node: ast.ClassDef) -> Iterator[ast.AST]:
    for child in _own(node):
        if isinstance(child, _SCOPES):
            yield child
        elif isinstance(child, ast.ClassDef):
            yield from _methods(child)


def findings(root: Path = ROOT, repository: Repository | None = None) -> list[str]:
    repository = repository or Repository(root)
    found = []
    for key, node in sorted(repository.classes.items()):
        _, mapped, unread = repository.declared(key)
        if mapped and unread:
            found.append(
                f"{repository.modules[key[0]].relative_to(root)}:{node.lineno} "
                f"{key[1]} can't be judged: base {', '.join(unread)} can't be read"
            )
    for module, path in sorted(repository.modules.items()):
        scope = _Scope(repository, module, repository.trees[module], {}, None)
        # A module's own names are read from the repository, not the scope.
        lines = sorted(set(_walk(scope)))
        found += [f"{path.relative_to(root)}:{line} {what}" for line, what in lines]
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    root = Path(arguments[0]).resolve() if arguments else ROOT
    repository = Repository(root)
    found = findings(root, repository)
    for line in found:
        print(line)
    print(f"columns that aren't there: {len(found)}")
    print(
        f"reads judged: {repository.judged}; not judged: {len(repository.loose)} "
        f"arguments without a kind, {repository.loose_reads} reads by a column's name"
    )
    return 1 if found else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
