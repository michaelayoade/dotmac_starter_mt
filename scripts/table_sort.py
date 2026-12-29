#!/usr/bin/env python3
"""Every table is defined, a detail of a named one, or technical with a reason.

Defined is read from the code (a ``Record``, or ``existing(Model, ...)``), and
counts only where the running app reaches the file: by the imports at the top of
a manifest, of the kernel's app or of the product. A file nothing loads is named. The
other two are said in ``docs/inventories/table_sort.txt``, one line each:

    detail | <module>.<table> | <module>.<the table it is part of>
    technical | <module>.<table> | <why nobody ever opens one>
    platform | <module>.<table> | <why it is the operator's and no company's>
    trail | <module>.<table> | <files that write it>; kept <how long>
    left | <module>.<table> | <files that still write it, or "nothing">; kept <...>

``left`` is for a table whose record was taken out and whose rows are kept. It
is counted apart, never as sorted.

A table is named with its module: two modules may each have ``documents``.

A table with neither is listed: it needs a definition, or its owner edits the
sort. The sort does not decide alone. A ``technical`` or ``detail`` table is
listed all the same where the code says otherwise:

- technical: its model is named in a list, page, search, export, report or
  action, or in a route; or a person's command makes or ends it;
- detail: it has a list, record page or route of its own, or a right of its own;
- trail (written by the system only, shown to people): a row is made, changed or
  removed anywhere but in the files it names, one of those holds a route, or it
  does not say how long its rows are kept;
- left: its model is on a page, list, export, action or route, it is written in
  a file it does not name, or it does not say how long its rows are kept. A
  person changing it in a named file is allowed.

There is no list of exceptions. Reads the source only; changes nothing. It goes
by names, so it can say too much: what it says is looked at, not excused.
Exit code 1 when something is listed.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SORT = ROOT / "docs/inventories/table_sort.txt"


#: Source files whose names say a person reads or acts through them.
_SURFACE = re.compile(
    r"(web|screens?|pages?|sections?|portal|reports?|registers?|exports?|lists?"
    r"|datasets?|actions?|public|api|slots?|steps|search|checks)(_|$)"
)
#: Calls that give a model a list, a page, a slot or an action.
_SHOWS = {
    "resource",
    "Dataset",
    "ListOf",
    "list_of",
    "Section",
    "EntriesSection",
    "slot",
    "action",
    "act",
    "Step",
    "Shown",
    "record_page",
}
_OWN_SURFACE = {"resource", "Dataset", "ListOf", "list_of", "record_page"}
_PERSON = re.compile(
    r"^(actor\w*|\w+_by(_id|_ref|_party_id)?|person\w*|user_id|ctx|principal\w*)$"
)
_ROUTES = {"get", "post", "put", "patch", "delete", "api_route"}


@dataclass
class Table:
    owner: str
    model: str = ""
    defined: bool = False
    #: Tables it points at, as far as the source says them in words.
    points_at: set[str] = field(default_factory=set)


def _text(node: ast.AST) -> str:
    return (
        node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        else ""
    )


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _targets(node: ast.AST) -> set[str]:
    found = set()
    for child in ast.walk(node):
        words = _text(child).split(".")
        if len(words) >= 2 and words[-1] in ("id", "tenant_id"):
            found.add(words[-2])
    return found - {"tenants", "parties", "roles", "dotmac_kernel"}


#: Where an app starts reading: every manifest, the kernel's own app, and every
#: file of the example product, which composes the fuller forms of modules.
_STARTS = ("manifest.py", "app_factory.py")


def _imported(tree: ast.Module, module: str, package: bool) -> Iterator[str]:
    """The modules ``tree`` imports when it is loaded: not inside a function."""
    held: list[ast.AST] = list(tree.body)
    while held:
        node = held.pop()
        if isinstance(node, ast.Import):
            yield from (name.name for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = module.split(".")
                up = up[: len(up) - node.level + (1 if package else 0)]
                base = ".".join([*up, base] if base else up)
            yield base
            yield from (f"{base}.{name.name}" for name in node.names)
        elif isinstance(node, ast.If) and _name(node.test) == "TYPE_CHECKING":
            held.extend(node.orelse)
        elif not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            held.extend(ast.iter_child_nodes(node))


def loaded(root: Path = ROOT) -> set[Path]:
    """The source files an app has read once every manifest is in."""
    files: dict[str, Path] = {}
    for source in (root / "packages").glob("*/src"):
        for path in source.rglob("*.py"):
            parts = path.relative_to(source).with_suffix("").parts
            files[".".join(parts).removesuffix(".__init__")] = path
    for path in (root / "app").rglob("*.py"):
        parts = path.relative_to(root).with_suffix("").parts
        files[".".join(parts).removesuffix(".__init__")] = path
    waiting = [
        name
        for name, path in files.items()
        if path.name in _STARTS or path.is_relative_to(root / "app")
    ]
    seen: set[str] = set()
    while waiting:
        module = waiting.pop()
        if module in seen or module not in files:
            continue
        seen.add(module)
        path = files[module]
        # loading a module loads the packages above it
        waiting.append(module.rpartition(".")[0])
        tree = ast.parse(path.read_text(encoding="utf-8"))
        waiting.extend(_imported(tree, module, path.name == "__init__.py"))
    return {files[name] for name in seen}


def unloaded(root: Path = ROOT) -> list[str]:
    """Definitions in files nothing loads: they do not exist in a running app."""
    read = loaded(root)
    found = []
    for source in [*(root / "packages").glob("*/src"), root / "app"]:
        for path in source.rglob("*.py"):
            if path in read or {"versions", "tests", "testing"} & set(path.parts):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and _name(node.func) == "existing":
                    said = _name(node.args[0]) if node.args else ""
                elif isinstance(node, ast.ClassDef) and any(
                    _name(target) == "__kind__"
                    for line in node.body
                    if isinstance(line, ast.Assign)
                    for target in line.targets
                ):
                    said = node.name
                else:
                    continue
                if said:
                    found.append(f"{path.relative_to(root)} | {said} is never loaded")
    return sorted(found)


def _looped(node: ast.For) -> set[str]:
    """The models a loop over a written-out list defines: ``for model, ... in
    ((A, ...), (B, ...)): existing(model, ...)``."""
    target, items = node.target, node.iter
    if not isinstance(items, ast.Tuple | ast.List):
        return set()
    first = target.elts[0] if isinstance(target, ast.Tuple) else target
    if not any(
        isinstance(call, ast.Call)
        and _name(call.func) == "existing"
        and call.args
        and _name(call.args[0]) == _name(first)
        for call in ast.walk(node)
    ):
        return set()
    return {
        _name(one.elts[0] if isinstance(one, ast.Tuple) else one) for one in items.elts
    }


def tables(root: Path = ROOT) -> dict[str, Table]:
    found: dict[str, Table] = {}
    models: dict[tuple[str, str], str] = {}
    read = loaded(root)
    defined: set[tuple[str, str]] = set()
    sources = [*(root / "packages").glob("*/src"), root / "app"]
    for source in sources:
        owner = (
            source.parent.name.removeprefix("dotmac-")
            if source.name == "src"
            else "app"
        )
        for path in sorted(source.rglob("*.py")):
            if {"versions", "tests", "testing"} & set(path.parts):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ClassDef):
                    said = {
                        _name(target): line.value
                        for line in node.body
                        if isinstance(line, ast.Assign)
                        for target in line.targets
                    }
                    if name := _text(said.get("__tablename__", node)):
                        item = found.setdefault(
                            f"{owner}.{name}", Table(owner, node.name)
                        )
                        item.points_at |= _targets(node)
                        item.defined |= path in read and "__kind__" in said
                        models[owner, node.name] = f"{owner}.{name}"
                elif isinstance(node, ast.Call) and node.args:
                    if _name(node.func) == "Table" and (name := _text(node.args[0])):
                        item = found.setdefault(f"{owner}.{name}", Table(owner))
                        item.points_at |= _targets(node)
                    elif path in read and _name(node.func) == "existing":
                        defined.add((owner, _name(node.args[0])))
                elif path in read and isinstance(node, ast.For):
                    defined |= {(owner, model) for model in _looped(node)}
    for key in defined:
        if key in models:
            found[models[key]].defined = True
    return found


def _is_route(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(
        isinstance(said, ast.Call)
        and isinstance(said.func, ast.Attribute)
        and said.func.attr in _ROUTES
        and "router" in _name(said.func.value).lower()
        for said in node.decorator_list
    )


def _named(node: ast.AST, models: dict[str, str]) -> set[str]:
    """The tables named under ``node``: by model, by ``_table(.., "x")`` or in
    a line of SQL."""
    found = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id in models:
            found.add(models[child.id])
        elif isinstance(child, ast.Call) and _name(child.func) in ("_table", "table"):
            found |= {models.get(f'"{_text(arg)}"', "") for arg in child.args}
        elif words := _text(child):
            if "FROM " in words or "JOIN " in words or words.startswith("."):
                found |= {
                    models.get(f'"{word}"', "")
                    for word in re.findall(r"\.([a-z_0-9]+)", words)
                }
    return found - {""}


def _persons(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether a person is behind the call: it says who."""
    said = function.args
    names = [a.arg for a in (*said.posonlyargs, *said.args, *said.kwonlyargs)]
    if "command" in names:
        return True
    for child in ast.walk(function):
        if isinstance(child, ast.Attribute):
            names.append(child.attr)
        elif isinstance(child, ast.keyword) and child.arg:
            names.append(child.arg)
    return any(_PERSON.match(name) for name in names)


def _chosen(tree: ast.Module, models: dict[str, str]) -> dict[str, set[str]]:
    """Functions that hand back a model: ``return A if x else B``."""
    found: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            for child in ast.walk(node):
                value = child.value if isinstance(child, ast.Return) else None
                if isinstance(value, ast.Name | ast.IfExp):
                    found.setdefault(node.name, set()).update(_named(value, models))
    return {name: tables for name, tables in found.items() if tables}


def _changes(
    function: ast.AST, models: dict[str, str], chosen: dict[str, set[str]]
) -> set[str]:
    """The tables a function makes or ends rows of."""
    held: dict[str, set[str]] = {}
    for child in ast.walk(function):
        if isinstance(child, ast.Assign) and isinstance(child.value, ast.Call):
            made = _named(child.value, models) | chosen.get(
                _name(child.value.func), set()
            )
            for target in child.targets:
                held[_name(target)] = made
    found = set()
    for child in ast.walk(function):
        if not isinstance(child, ast.Call):
            continue
        called = _name(child.func)
        if isinstance(child.func, ast.Call):
            found |= chosen.get(_name(child.func.func), set())
        elif called in chosen:
            continue
        if called in models:
            found.add(models[called])
        elif called in held and isinstance(child.func, ast.Name):
            found |= held[called]
        elif called in ("insert", "pg_insert", "delete", "add", "add_all"):
            for arg in child.args:
                found |= _named(arg, models)
                if isinstance(arg, ast.Name):
                    found |= held.get(arg.id, set())
    return found


def _uses(
    tree: ast.Module, models: dict[str, str], surface: bool
) -> Iterator[tuple[str, str]]:
    if surface:
        body = [n for n in tree.body if not isinstance(n, ast.Import | ast.ImportFrom)]
        for table in _named(ast.Module(body, []), models):
            yield "shown", table
    chosen = _chosen(tree, models)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node.func) in _SHOWS:
            for table in _named(node, models):
                yield "shown", table
            if _name(node.func) in _OWN_SURFACE and node.args:
                for table in _named(node.args[0], models):
                    yield "own", table
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if _is_route(node):
                for table in _named(node, models):
                    yield "shown", table
                for table in _changes(node, models, chosen):
                    yield "own", table
            if _persons(node):
                for table in _changes(node, models, chosen):
                    yield "made", table


def used(known: dict[str, Table], root: Path = ROOT) -> dict[str, dict[str, str]]:
    """table to what the code does with it: ``shown``, ``own`` and ``made``,
    each with where."""
    result: dict[str, dict[str, str]] = {}
    models: dict[str, dict[str, str]] = {}
    for key, item in known.items():
        bare = key.split(".", 1)[1]
        here = models.setdefault(item.owner, {})
        here[f'"{bare}"'] = key
        here.setdefault(f'"{bare.removeprefix("platform_")}"', key)
        if item.model:
            here[item.model] = key
    sources = [
        *(root / "packages").glob("*/src/**/*.py"),
        *(root / "app").rglob("*.py"),
    ]
    for path in sorted(sources):
        if {"versions", "tests", "testing"} & set(path.parts):
            continue
        if path.name in ("models.py", "__init__.py"):
            continue
        source = path.read_text(encoding="utf-8")
        parts = path.relative_to(root).parts
        owner = parts[1].removeprefix("dotmac-") if parts[0] == "packages" else "app"
        seen = dict(models.get(owner, {}))
        for other, words in models.items():
            if other != owner and f"dotmac_{other.replace('-', '_')}" in source:
                # another module's table is reached only by its model
                seen |= {k: v for k, v in words.items() if not k.startswith('"')}
        if not seen:
            continue
        surface = bool(_SURFACE.search(path.stem)) or "screens" in parts
        for what, table in _uses(ast.parse(source), seen, surface):
            result.setdefault(table, {}).setdefault(what, "/".join(parts[-2:]))
    return result


_WRITES = {"insert", "pg_insert", "update", "delete"}
_SQL_WRITE = re.compile(r"(?i)\b(update|delete from|insert into)\s+(\w+\.)?(\w+)")


def _typed(annotation: ast.AST | None, models: dict[str, str]) -> set[str]:
    """The tables whose model an annotation names."""
    if annotation is None:
        return set()
    found = set()
    for child in ast.walk(annotation):
        if _model(child, models):
            found.add(models[_name(child)])
        elif _text(child) in models:
            found.add(models[_text(child)])
    return found


def _touches(
    function: ast.AST,
    models: dict[str, str],
    returns: dict[str, set[str]] | None = None,
) -> tuple[set[str], set[str]]:
    """The tables a function makes rows of, and those it changes or removes. A
    row is known by its model in the line that fetched it, by the parameter's
    type, or by what the helper that fetched it says it returns."""
    held: dict[str, set[str]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.arg) and (typed := _typed(node.annotation, models)):
            held[node.arg] = typed
    made: set[str] = set()
    changed: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign | ast.For):
            value = node.value if isinstance(node, ast.Assign) else node.iter
            named = {models[_name(c)] for c in ast.walk(value) if _model(c, models)}
            for call in ast.walk(value):
                if isinstance(call, ast.Call):
                    named |= (returns or {}).get(_name(call.func), set())
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and named:
                    held[target.id] = named
    for node in ast.walk(function):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            if isinstance(node.value, ast.Name):
                changed |= held.get(node.value.id, set())
        elif isinstance(node, ast.Call):
            called = _name(node.func)
            if called in models:
                made.add(models[called])
            elif called in _WRITES:
                named_in = [*node.args]
                if isinstance(node.func, ast.Attribute):
                    named_in.append(node.func.value)
                found = set()
                for arg in named_in:
                    for child in ast.walk(arg):
                        if _model(child, models):
                            found.add(models[_name(child)])
                        elif isinstance(child, ast.Name):
                            found |= held.get(child.id, set())
                (made if "insert" in called else changed).update(found)
        elif said := _SQL_WRITE.search(_text(node)):
            bare = {name.split(".", 1)[1]: name for name in models.values()}
            if said.group(3) in bare:
                into = said.group(1).lower() == "insert into"
                (made if into else changed).add(bare[said.group(3)])
    return made, changed


def _model(node: ast.AST, models: dict[str, str]) -> bool:
    if isinstance(node, ast.Attribute):
        return _name(node.value) == "models" and node.attr in models
    return isinstance(node, ast.Name) and node.id in models


def _takes_person(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether the call says who: by a parameter, or by a field it reads or
    hands on."""
    said = function.args
    names = [a.arg for a in (*said.posonlyargs, *said.args, *said.kwonlyargs)]
    for child in ast.walk(function):
        if isinstance(child, ast.Attribute):
            names.append(child.attr)
        elif isinstance(child, ast.keyword) and child.arg:
            names.append(child.arg)
    return any(_PERSON.match(name) for name in names if name not in _QUERY_WORDS)


#: Words of a query that look like "who did it".
_QUERY_WORDS = {"order_by", "group_by", "partition_by"}
_FETCHES = {"get", "select", "scalar", "scalars", "query"}


def _makes_only(function: ast.AST, models: dict[str, str]) -> set[str]:
    """The tables a function makes a row of without fetching any: what it hands
    back is new, so a field set on it changes nothing that stood."""
    calls = {
        _name(node.func) for node in ast.walk(function) if isinstance(node, ast.Call)
    }
    if calls & _FETCHES:
        return set()
    return {models[name] for name in calls if name in models}


def _handed(tree: ast.Module) -> set[str]:
    """What a file calls or hands over to be called."""
    imported = {
        one.asname or one.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for one in node.names
    }
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            found.add(_name(node.func))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            found.add(node.id)
        elif isinstance(node, ast.Attribute) and _name(node.value) in imported:
            found.add(node.attr)
    return found


_ROADS = {
    "definitions.py",
    "record_kinds.py",
    "actions.py",
    "commands.py",
    "records.py",
}
#: A writer no line can name away.
_CHANGES = "a person changes it"


def _here(
    tree: ast.Module, owner: str, models: dict[str, dict[str, str]]
) -> dict[str, str]:
    """A file's names for tables: its own module's models, and what it imports
    from a module, under the name it gives it."""
    names = dict(models.get(owner, {}))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            other = (
                top.removeprefix("dotmac_").replace("_", "-")
                if not node.level
                else owner
            )
            for one in node.names:
                if one.name in models.get(other, {}):
                    names[one.asname or one.name] = models[other][one.name]
    return names


def writes(known: dict[str, Table], root: Path = ROOT) -> dict[str, set[str]]:
    """table to every source file that makes, changes or removes its rows. A
    file a person comes through (routes, definitions, actions, commands,
    records, screens) is said so, also when it only calls or hands over what
    writes: the owner's for a new row, anybody's for a change. A change by a
    person is said apart."""
    models: dict[str, dict[str, str]] = {}
    for name, item in known.items():
        if item.model:
            models.setdefault(item.owner, {})[item.model] = name
    sources = [
        *(root / "packages").glob("*/src/**/*.py"),
        *(root / "app").rglob("*.py"),
    ]
    found: dict[str, set[str]] = {}
    writers: dict[tuple[str, str], set[str]] = {}  # (function, "made"/"changed")
    person: dict[str, tuple[str, set[str], str]] = {}
    local: dict[str, set[str]] = {}  # a road, the functions it defines itself
    read = []
    returns: dict[str, dict[str, set[str]]] = {}  # owner, helper, tables
    for path in sorted(sources):
        if {"versions", "tests", "testing", "migrations"} & set(path.parts):
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        parts = path.relative_to(root).parts
        owner = parts[1].removeprefix("dotmac-") if parts[0] == "packages" else "app"
        names = _here(tree, owner, models)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if typed := _typed(node.returns, names) - _makes_only(node, names):
                    mine = returns.setdefault(owner, {})
                    mine.setdefault(node.name, set()).update(typed)
        read.append((path, source, tree))
    for path, source, tree in read:
        parts = path.relative_to(root).parts
        owner = parts[1].removeprefix("dotmac-") if parts[0] == "packages" else "app"
        where = "/".join(parts[-2:])
        names = _here(tree, owner, models)
        said = ""
        if (
            path.name in _ROADS
            or "screens" in parts
            or any(_is_route(node) for node in ast.walk(tree))
        ):
            said = " (a person's road)"
            person[where] = (owner, _handed(tree), source)
            local[where] = {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            }
        if not names:
            continue
        helpers = returns.get(owner, {})
        made, changed = _touches(tree, names, helpers)
        for table in made | changed:
            found.setdefault(table, set()).add(where + said)
        if said:
            for table in changed:
                found[table].add(f"{where} ({_CHANGES})")
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                touched = _touches(node, names, helpers)
                if _takes_person(node):
                    for table in touched[1]:
                        found.setdefault(table, set()).add(
                            f"{where} ({_CHANGES}: {node.name})"
                        )
                for what, tables in zip(("made", "changed"), touched, strict=True):
                    if tables:
                        writers.setdefault((node.name, what), set()).update(tables)
    for where, (owner, calls, source) in person.items():
        for (function, what), tables in writers.items():
            # its own, or another file's private one, is not the writer
            if function not in calls - local[where] or function.startswith("_"):
                continue
            for table in tables:
                module = table.split(".", 1)[0]
                if module == owner or (
                    what == "changed" and f"dotmac_{module.replace('-', '_')}" in source
                ):
                    why = _CHANGES if what == "changed" else "a person's road"
                    found.setdefault(table, set()).add(f"{where} ({why}: {function})")
    return found


def _trail_breaks(why: str, written: set[str]) -> str:
    files, _, kept = why.partition(";")
    writers = {one.strip() for one in files.split(",") if one.strip()}
    if not kept.strip().startswith("kept "):
        return "say how long its rows are kept"
    if changed := sorted(one for one in written if f"({_CHANGES}" in one):
        return f"not a trail: {', '.join(changed)}"
    if others := sorted(written - writers):
        return f"also written in {', '.join(others)}"
    return ""


def _left_breaks(why: str, seen: dict[str, str], written: set[str]) -> str:
    files, _, kept = why.partition(";")
    writers = {one.strip() for one in files.split(",") if one.strip()}
    if not kept.strip().startswith("kept "):
        return "say how long its rows are kept"
    if where := seen.get("shown") or seen.get("own"):
        return f"shown in {where}"
    if others := sorted({one.split(" (")[0] for one in written} - writers):
        return f"also written in {', '.join(others)}"
    return ""


def rights(root: Path = ROOT) -> set[str]:
    """The record words of the declared rights: ``module.<word>.verb``."""
    code = r'"([a-z_]+)\.([a-z_]+)\.(?:read|change|manage|write)"'
    return {
        f"{module}.{word}"
        for path in (root / "packages").glob("*/src/*/*.py")
        if path.name in ("manifest.py", "permissions.py")
        for module, word in re.findall(code, path.read_text(encoding="utf-8"))
    }


def _breaks(key: str, kind: str, seen: dict[str, str], declared: set[str]) -> str:
    """Why the code does not let ``kind`` stand for this table; "": it does."""
    if kind == "technical":
        if "shown" in seen:
            return f"shown in {seen['shown']}"
        if "made" in seen:
            return f"a person makes or ends it in {seen['made']}"
    elif kind == "detail":
        if "own" in seen:
            return f"opened by itself in {seen['own']}"
        owner, _, table = key.partition(".")
        one = table[:-3] + "y" if table.endswith("ies") else table.removesuffix("s")
        if f"{owner.replace('-', '_')}.{one}" in declared:
            return "has a right of its own"
    return ""


def sort(path: Path = SORT) -> dict[str, tuple[str, str]]:
    """``module.table`` to (``detail``, its parent), or (``technical`` or
    ``platform``, why)."""
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            kind, table, said = (part.strip() for part in line.split("|", 2))
            result[table] = (kind, said)
    return result


def unanswered(
    known: dict[str, Table],
    said: dict[str, tuple[str, str]],
    seen: dict[str, dict[str, str]] | None = None,
    declared: set[str] | None = None,
    written: dict[str, set[str]] | None = None,
) -> list[str]:
    listed = []
    for name, item in sorted(known.items(), key=lambda one: (one[1].owner, one[0])):
        if item.defined:
            continue
        kind, why = said.get(name, ("", ""))
        does = (seen or {}).get(name, {})
        if broken := _breaks(name, kind, does, declared or set()):
            listed.append(f"{item.owner} | {name} | said {kind}: {broken}")
            continue
        if kind == "trail":
            if broken := _trail_breaks(why, (written or {}).get(name, set())):
                listed.append(f"{item.owner} | {name} | said trail: {broken}")
            continue
        if kind == "left":
            if broken := _left_breaks(why, does, (written or {}).get(name, set())):
                listed.append(f"{item.owner} | {name} | said left: {broken}")
            continue
        if kind == "detail" and why in known and why != name:
            continue
        if kind in ("technical", "platform") and why:
            continue
        listed.append(f"{item.owner} | {name}")
    listed += [
        f"sort | {name} is no table here, or is now defined"
        for name in sorted(said)
        if name not in known or known[name].defined
    ]
    return listed


def main() -> int:
    known, said = tables(), sort()
    listed = [
        *unloaded(),
        *unanswered(known, said, used(known), rights(), writes(known)),
    ]
    for line in listed:
        print(line)
    defined = sum(item.defined for item in known.values())
    left = sum(kind == "left" for kind, _ in said.values())
    print(
        f"tables {len(known)}: defined {defined}, sorted {len(said) - left}, "
        f"left over {left}, listed {len(listed)}"
    )
    return 1 if listed else 0


if __name__ == "__main__":
    sys.exit(main())
