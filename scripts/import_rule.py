"""The import rule between modules.

A file of one module may import another module only if

* the package's own manifest declares it a dependency (``dependencies`` or
  ``tenant_dependencies``; ``works_with`` is not enough), or
* the same file declares a manifest or variant that does, or
* the file is a link (``joins=(...)``) that names it, or
* every file declaring a manifest that reaches it needs it: its own, or the
  one it is built on. Reached means imported, at load or inside a function, or
  named as ``"dotmac_x.file:handler"``. A file no manifest reaches gets
  nothing from this.

The package's own manifest is the one with the package's code (the root
``manifest.py`` when the code comes from a dictionary). What a variant needs
counts for its file only.

Loading a file loads what it imports at the top. So a file that loads another
module's file also needs what that file loads and its module doesn't declare
(found by following top-level imports inside that package; one guarded by
``try`` or ``suppress`` is not followed).

And the imports between modules make no circle. There is no list of exceptions.

    python scripts/import_rule.py [root]                every breach, exit 1
    python scripts/import_rule.py --base <rev> [root]   only new ones fail: no
        breach that wasn't at <rev>, so the number never rises

Source is read; nothing is run. Exit 2: <rev> can't be read. Not seen: tables
named in SQL, modules named as text, the application's own wiring.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT = Path(__file__).resolve().parents[1]
#: Not modules: every module stands on them.
_FOUNDATIONS = frozenset({"dotmac_kernel", "dotmac_ui"})
_MANIFESTS = ("ModuleManifest", "module_manifest", "replace")
_NEEDS = ("dependencies", "tenant_dependencies")


@dataclass(frozen=True)
class Module:
    codes: frozenset[str]
    dependencies: frozenset[str]


@dataclass(frozen=True, order=True)
class Breach:
    file: str
    line: int
    owner: str
    imports: str
    note: str = ""

    def __str__(self) -> str:
        note = f" ({self.note})" if self.note else ""
        return f"{self.file}:{self.line}: {self.owner} imports {self.imports}{note}"


def _sources(root: Path) -> dict[str, Path]:
    return {
        path.name: path
        for path in sorted(root.glob("packages/*/src/dotmac_*"))
        if path.is_dir()
    }


def declared_modules(root: Path) -> dict[str, Module]:
    """What each package's manifest declares, read from the source (some
    packages can't be imported without their compiled parts). A package with
    no manifest is a library, not a module."""
    found = {}
    for package, source in _sources(root).items():
        if package in _FOUNDATIONS:
            continue
        codes: set[str] = set()
        dependencies: set[str] = set()
        declared = False
        suffix = package.removeprefix("dotmac_")
        for path in sorted(source.rglob("*.py")):
            tree = ast.parse(path.read_text("utf-8"))
            for names in _declarations(tree):
                declared = True
                code = _read(tree, names.get("code"))
                codes |= code
                if suffix in code or (not code and path == source / "manifest.py"):
                    dependencies |= _needs(tree, names)
        if declared:
            codes.add(suffix)
            found[package] = Module(frozenset(codes), frozenset(dependencies))
    return found


def _declarations(tree: ast.Module) -> Iterator[dict[str, ast.expr]]:
    """The arguments of each manifest made here (not of a variant, nor a link),
    and of a dictionary handed to one."""
    made = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call(node) in _MANIFESTS[:2]:
            names = {k.arg: k.value for k in node.keywords if k.arg}
            if "joins" not in names:
                made = True
                yield names
    if not made:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call(node) == "dict":
            yield {k.arg: k.value for k in node.keywords if k.arg}
        elif isinstance(node, ast.Dict):
            yield {
                k.value: v
                for k, v in zip(node.keys, node.values, strict=True)
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }


def _needs(tree: ast.Module, names: Mapping[str, ast.expr]) -> set[str]:
    return _read(tree, names.get("dependencies")) | _read(
        tree, names.get("tenant_dependencies")
    )


def _read(tree: ast.Module, value: ast.expr | None) -> set[str]:
    """The literal names in ``value``, following a constant of the same file."""
    if value is None:
        return set()
    held = {
        target.id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None
        for target in getattr(node, "targets", [getattr(node, "target", None)])
        if isinstance(target, ast.Name)
        and not (isinstance(node.value, ast.Call) and _call(node.value) in _MANIFESTS)
    }
    # ``module.dependencies`` is the base's own list, not every word said in it.
    attribute_of = {
        id(node.value) for node in ast.walk(value) if isinstance(node, ast.Attribute)
    }
    found: set[str] = set()
    for node in ast.walk(value):
        if id(node) in attribute_of:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
        elif isinstance(node, ast.Name) and node.id in held:
            found |= _read(tree, held.pop(node.id))
    return found


def _call(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _named(tree: ast.Module, keyword: str) -> set[str]:
    """The names given as ``keyword`` to a manifest or variant in this file."""
    found: set[str] = set()
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and _call(call) in _MANIFESTS:
            for item in call.keywords:
                if item.arg == keyword:
                    found |= _read(tree, item.value)
    return found


def _imports(tree: ast.Module) -> Iterator[tuple[int, str, bool]]:
    """``(line, top package, for type checking only)``."""
    typed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
            typed.update(id(inner) for line in node.body for inner in ast.walk(line))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", ""))
            in ("import_module", "__import__", "import_string")
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            names = [str(node.args[0].value)]
        else:
            continue
        for name in names:
            yield node.lineno, name.split(".")[0], id(node) in typed


def _dotted(source: Path, path: Path) -> str:
    parts = path.relative_to(source.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _points_at(
    package: str, dotted: str, is_package: bool, tree: ast.Module
) -> Iterator[str]:
    """The names in this package that a file imports or names as a handler. A
    link's target is not one: the link is a manifest of its own."""
    handler = re.compile(rf"{package}(\.\w+)*:\w+")
    linked = {
        id(inner)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _call(node) == "LinkRef"
        for inner in ast.walk(node)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = dotted.split(".")
                keep = len(parts) - node.level + (1 if is_package else 0)
                base = ".".join([*parts[:keep], *([base] if base else [])])
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in linked
            and handler.fullmatch(node.value)
        ):
            yield node.value.split(":")[0]


def _declared_needs(files: Mapping[str, ast.Module]) -> dict[str, set[str]]:
    """For each file that declares a manifest or variant, what all of those it
    declares need beyond the package's own."""
    imported: dict[str, dict[str, tuple[str, str]]] = {}
    for dotted, tree in files.items():
        imported[dotted] = {
            alias.asname or alias.name: (node.module or "", alias.name)
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and not node.level
            for alias in node.names
        }
    found: dict[str, list[set[str]]] = {}

    def base_of(
        dotted: str, value: ast.expr, seen: set[tuple[str, str]]
    ) -> set[str] | None:
        """What the manifest ``value`` stands for needs; ``None``: not one."""
        if not isinstance(value, ast.Name):
            return of(dotted, value, seen)
        where = (dotted, value.id)
        if where in seen:
            return None
        seen.add(where)
        for node in files[dotted].body:
            if isinstance(node, ast.Assign | ast.AnnAssign) and any(
                isinstance(t, ast.Name) and t.id == value.id
                for t in getattr(node, "targets", [getattr(node, "target", None)])
            ):
                return of(dotted, node.value, seen) if node.value else None
        other, name = imported[dotted].get(value.id, ("", ""))
        if other in files:
            return base_of(other, ast.Name(id=name), seen)
        return None

    def spread(dotted: str, value: ast.expr, seen: set[tuple[str, str]]) -> set[str]:
        """What a ``**`` argument says: a dictionary written here, held under a
        name, or handed back by a function."""
        tree = files[dotted]
        found: set[str] = set()
        for node in ast.walk(value):
            if isinstance(node, ast.Dict):
                for key, held in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value in _NEEDS:
                        found |= _read(tree, held)
            elif isinstance(node, ast.Call) and _call(node) == "dict":
                found |= _needs(tree, {k.arg: k.value for k in node.keywords if k.arg})
            elif isinstance(node, ast.Name) and (dotted, node.id) not in seen:
                seen.add((dotted, node.id))
                where, name = imported[dotted].get(node.id, (dotted, node.id))
                if where not in files:
                    continue
                for held in files[where].body:
                    if isinstance(held, ast.FunctionDef) and held.name == name:
                        for inner in held.body:
                            found |= spread(where, inner, seen)
                    elif isinstance(held, ast.Assign | ast.AnnAssign) and any(
                        isinstance(t, ast.Name) and t.id == name
                        for t in getattr(
                            held, "targets", [getattr(held, "target", None)]
                        )
                    ):
                        if held.value is not None:
                            found |= spread(where, held.value, seen)
        return found

    def of(dotted: str, value: ast.expr, seen: set[tuple[str, str]]) -> set[str] | None:
        """``None``: not a manifest."""
        if not isinstance(value, ast.Call):
            return None
        called = _call(value)
        names = {k.arg: k.value for k in value.keywords if k.arg}
        tree = files[dotted]
        literal = _needs(tree, names) | _read(tree, names.get("joins"))
        if called in _MANIFESTS[:2]:
            for item in value.keywords:
                if item.arg is None:
                    literal |= spread(dotted, item.value, set())
            return literal
        if not value.args:
            return None
        if called.startswith("with_"):
            return base_of(dotted, value.args[0], seen)
        if called == "replace":
            base = base_of(dotted, value.args[0], seen)
            if base is None and not set(_NEEDS) & set(names):
                return None  # something else being copied
            return literal | (base or set())
        return None

    for dotted, tree in files.items():
        #: said by assignment: ``said["dependencies"] = ...``
        by_key: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value in _NEEDS
                    ):
                        by_key |= _read(tree, node.value)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                needs = of(dotted, node, set())
                if needs is None:
                    continue
                called = _call(node)
                if called.startswith("with_") and dotted not in found:
                    # applied to another file's manifest: that call's own needs
                    other, name = imported[dotted].get(called, ("", ""))
                    if other in files:
                        for inner in ast.walk(files[other]):
                            if (
                                isinstance(inner, ast.FunctionDef)
                                and inner.name == name
                            ):
                                for call in ast.walk(inner):
                                    if isinstance(call, ast.Call):
                                        needs |= _needs(
                                            files[other],
                                            {
                                                k.arg: k.value
                                                for k in call.keywords
                                                if k.arg
                                            },
                                        )
                found.setdefault(dotted, []).append(needs | by_key)
    return {
        dotted: set.intersection(*each) if each else set()
        for dotted, each in found.items()
    }


def _by_reach(
    package: str, source: Path, files: Mapping[Path, ast.Module]
) -> dict[Path, set[str]]:
    """For each file a manifest reaches: what every reaching one needs."""
    paths = {_dotted(source, path): path for path in files}
    trees = {dotted: files[path] for dotted, path in paths.items()}
    edges: dict[str, set[str]] = {}
    for dotted, path in paths.items():
        named = set(
            _points_at(package, dotted, path.name == "__init__.py", trees[dotted])
        )
        # importing a file runs the packages above it
        for name in (*named, dotted):
            parts = name.split(".")
            named |= {".".join(parts[:i]) for i in range(1, len(parts))}
        edges[dotted] = {name for name in named if name in paths and name != dotted}
    allowed: dict[str, set[str]] = {}
    for start, needs in _declared_needs(trees).items():
        seen = {start}
        todo = [start]
        while todo:
            for name in edges[todo.pop()]:
                if name not in seen:
                    seen.add(name)
                    todo.append(name)
        for name in seen:
            allowed[name] = allowed[name] & needs if name in allowed else set(needs)
    return {paths[dotted]: needs for dotted, needs in allowed.items()}


def _at_load(tree: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    """The imports that run as the file is loaded and fail with it: not those in
    a function, under ``try`` or ``suppress``, or for type checking only."""
    todo: list[ast.stmt] = list(tree.body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node
        elif isinstance(node, ast.If):
            todo += node.orelse
            if "TYPE_CHECKING" not in ast.dump(node.test):
                todo += node.body
        elif isinstance(node, ast.With) and not any(
            isinstance(item.context_expr, ast.Call)
            and _call(item.context_expr) == "suppress"
            for item in node.items
        ):
            todo += node.body
        elif isinstance(node, ast.ClassDef | ast.For | ast.While):
            todo += node.body


def _imported(
    node: ast.Import | ast.ImportFrom, dotted: str, is_package: bool
) -> Iterator[str]:
    """Every name the statement may load, the packages above each with it."""
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
    else:
        base = node.module or ""
        if node.level:
            parts = dotted.split(".")
            keep = len(parts) - node.level + (1 if is_package else 0)
            base = ".".join([*parts[:keep], *([base] if base else [])])
        names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
    for name in names:
        parts = name.split(".")
        yield from (".".join(parts[:i]) for i in range(1, len(parts) + 1))


class _Loading:
    """What loading a name of a module's package loads, package after package."""

    def __init__(self, sources: Mapping[str, Path], modules: Mapping[str, Module]):
        self.files = {
            _dotted(sources[package], path): path
            for package in modules
            for path in sources[package].rglob("*.py")
        }
        self.direct: dict[str, set[str]] = {}

    def _direct(self, dotted: str) -> set[str]:
        if dotted not in self.direct:
            path = self.files[dotted]
            self.direct[dotted] = {
                name
                for node in _at_load(ast.parse(path.read_text("utf-8")))
                for name in _imported(node, dotted, path.name == "__init__.py")
                if name in self.files
            }
        return self.direct[dotted]

    def packages(self, names: set[str]) -> set[str]:
        seen = {name for name in names if name in self.files}
        todo = list(seen)
        while todo:
            for name in self._direct(todo.pop()):
                if name not in seen:
                    seen.add(name)
                    todo.append(name)
        return {name.split(".")[0] for name in seen}


def _with_theirs(codes: set[str], modules: Mapping[str, Module]) -> set[str]:
    """``codes`` and what those modules cannot be installed without."""
    held = set(codes)
    while True:
        more = {
            code
            for module in modules.values()
            if module.codes & held
            for code in module.dependencies
        }
        if more <= held:
            return held
        held |= more


def breaches(
    root: Path, modules: Mapping[str, Module]
) -> tuple[list[Breach], list[list[str]]]:
    """Every import against the rule, and every circle of packages."""
    found: list[Breach] = []
    edges: dict[str, set[str]] = {package: set() for package in modules}
    sources = _sources(root)
    loading = _Loading(sources, modules)
    for package, module in modules.items():
        files = {
            path: ast.parse(path.read_text("utf-8"))
            for path in sorted(sources[package].rglob("*.py"))
        }
        elsewhere = set().union(*(_named(t, "dependencies") for t in files.values()))
        reach = _by_reach(package, sources[package], files)
        for path, tree in files.items():
            allowed = (
                module.dependencies
                | reach.get(path, set())
                | _named(tree, "dependencies")
                | _named(tree, "tenant_dependencies")
                | _named(tree, "joins")
            )
            for line, target, typed in _imports(tree):
                other = modules.get(target)
                if other is None or target == package:
                    continue
                edges[package].add(target)
                if other.codes & allowed:
                    continue
                notes = []
                if other.codes & elsewhere:
                    notes.append("only a variant elsewhere declares it")
                if typed:
                    notes.append("for type checking only")
                found.append(
                    Breach(
                        str(path.relative_to(root)),
                        line,
                        package,
                        target,
                        "; ".join(notes),
                    )
                )
            held = _with_theirs(allowed, modules)
            dotted = _dotted(sources[package], path)
            said = {(b.imports, b.file) for b in found}
            for node in _at_load(tree):
                names = set(_imported(node, dotted, path.name == "__init__.py"))
                others = {name for name in names if name.split(".")[0] != package}
                for target in sorted(loading.packages(others)):
                    other = modules.get(target)
                    where = str(path.relative_to(root))
                    if other is None or target == package or other.codes & held:
                        continue
                    if (target, where) not in said:
                        said.add((target, where))
                        note = "loaded by what it imports"
                        found.append(Breach(where, node.lineno, package, target, note))
    return sorted(found), circles(edges)


def circles(edges: Mapping[str, set[str]]) -> list[list[str]]:
    """The groups of packages that reach each other."""

    def reached(start: str) -> set[str]:
        seen: set[str] = set()
        todo = [start]
        while todo:
            for name in edges.get(todo.pop(), ()):
                if name not in seen:
                    seen.add(name)
                    todo.append(name)
        return seen

    reach = {name: reached(name) for name in edges}
    groups = {
        tuple(sorted({a, *(b for b in reach[a] if a in reach.get(b, ()))}))
        for a in edges
        if a in reach[a]
    }
    return [list(group) for group in sorted(groups)]


def new_since(
    before: tuple[list[Breach], list[list[str]]],
    now: tuple[list[Breach], list[list[str]]],
) -> tuple[list[Breach], list[list[str]]]:
    """What wasn't there before. A breach is its file and what it imports: a
    moved line is the same one, a moved file or a second import is new."""
    left = Counter((b.file, b.imports) for b in before[0])
    added = []
    for breach in now[0]:
        key = (breach.file, breach.imports)
        if left[key]:
            left[key] -= 1
        else:
            added.append(breach)
    loops = [
        loop for loop in now[1] if not any(set(loop) <= set(old) for old in before[1])
    ]
    return added, loops


def _stands(text: str) -> tuple[list[Breach], list[list[str]]]:
    """The findings of the line ``--pieces`` prints."""
    for line in reversed(text.splitlines()):
        if line.startswith('{"stands":'):
            found, loops = json.loads(line)["stands"]
            return [Breach(*breach) for breach in found], loops
    raise ValueError("no answer about what stands in the tree")


def at_revision(root: Path, rev: str) -> tuple[list[Breach], list[list[str]]]:
    """The same check, on the sources of ``rev``."""
    packed = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", rev, "--", "packages"],
        check=True,
        capture_output=True,
    ).stdout
    with (
        tempfile.TemporaryDirectory() as folder,
        tarfile.open(fileobj=io.BytesIO(packed)) as tar,
    ):
        for member in tar:
            if member.isfile() and member.name.endswith(".py"):
                tar.extract(member, folder, filter="data")
        base = Path(folder)
        return breaches(base, declared_modules(base))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="The import rule between modules.")
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--base", help="fail only on what this revision hadn't")
    parser.add_argument("--pieces", action="store_true", help="print what stands")
    parser.add_argument("--before", type=Path, help="a kept answer of --pieces")
    said = parser.parse_args(argv[1:])
    root = said.root.resolve()
    found, loops = breaches(root, declared_modules(root))
    if said.pieces:
        rows = [[b.file, b.line, b.owner, b.imports, b.note] for b in found]
        print(json.dumps({"stands": [rows, loops], "stood_in": []}))
        return 0
    failing, new_loops, total = found, loops, ""
    if said.base or said.before:
        try:
            if said.before:
                before = _stands(said.before.read_text(encoding="utf-8"))
            else:
                before = at_revision(root, said.base)
        except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError):
            print(f"the base {said.base or said.before!r} can't be read")
            return 2
        failing, new_loops = new_since(before, (found, loops))
        total = f"; at the base {len(before[0])}, new {len(failing)}"
    for breach in failing:
        print(breach)
    for loop in new_loops:
        print(f"circle: {', '.join(loop)}")
    owners = Counter(breach.owner for breach in found)
    for owner, number in sorted(owners.items(), key=lambda item: (-item[1], item[0])):
        print(f"{owner}: {number}")
    pairs = {(breach.owner, breach.imports) for breach in found}
    print(
        f"{len(found)} breaches in {len({b.file for b in found})} files, "
        f"{len(pairs)} pairs, {len(owners)} owners; {len(loops)} circles{total}"
    )
    return 1 if failing or new_loops else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
