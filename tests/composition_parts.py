"""A small app for one set of modules, made from the example app's own wiring.

The example app connects its modules in ``app/`` with statements that import
many of them. For a set, those files are read and only the statements whose
modules are all in the set are run: a connection is there when both ends are.
Nothing is typed here; the files are the source.

``declared`` (needs the whole app, so its own process) says, per module, which
expression of the app makes its manifest and which platform packages that
needs. ``build`` (a fresh process) makes the app of one set from that, and
``Watch`` notes every import of a module package the set does not hold.
"""

from __future__ import annotations

import ast
import importlib
import importlib.abc
import sys
import types
from collections.abc import Callable, Iterable
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
#: Run as themselves; every other file under ``app.`` is read and cut.
_WHOLE = ("app", "app.example", "app.features")
#: What a set doesn't take from the files: its own list of modules and spec.
_LISTS = frozenset({"assembly", "MODULES", "_modules", "modules", "_extra",
                    "_swapped"})  # fmt: skip
_REFERENCE = "app.assembly"
_EXAMPLE = "app.example.assembly"


def _file(module: str) -> Path | None:
    path = ROOT.joinpath(*module.split(".")).with_suffix(".py")
    return path if path.is_file() else None


def _cut_here(module: str) -> bool:
    return (
        module.startswith("app.")
        and module not in _WHOLE
        and not module.startswith("app.features.")
        and _file(module) is not None
    )


def _top(module: str) -> str:
    return module.split(".")[0]


def _ours(package: str) -> bool:
    """A platform package other than the kernel: it may be left out."""
    return package.startswith("dotmac_") and package != "dotmac_kernel"


def _names(node: ast.AST) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    """Names read, platform modules imported inside, and ``name.attribute``."""
    read, imported, attributes = set(), set(), set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load):
            read.add(inner.id)
        elif isinstance(inner, ast.Attribute) and isinstance(inner.value, ast.Name):
            attributes.add((inner.value.id, inner.attr))
        elif isinstance(inner, ast.ImportFrom) and inner.module and not inner.level:
            imported.add(_top(inner.module))
        elif isinstance(inner, ast.Import):
            imported |= {_top(alias.name) for alias in inner.names}
    return read, imported, attributes


def _targets(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


@cache
def _sources() -> dict[str, Path]:
    """Platform package to the source folder it is in. Read once: a search per
    name took most of a load."""
    return {
        entry.name: src
        for src in ROOT.glob("packages/*/src")
        for entry in src.iterdir()
        if entry.is_dir()
    }


@cache
def _platform_file(module: str) -> Path | None:
    src = _sources().get(_top(module))
    if src is None:
        return None
    parts = module.split(".")
    for path in (src.joinpath(*parts).with_suffix(".py"),
                 src.joinpath(*parts, "__init__.py")):  # fmt: skip
        if path.is_file():
            return path
    return None


@cache
def _reaches(module: str) -> frozenset[str]:
    """The platform packages this platform file imports as it loads, through
    the files of its own package."""
    found: set[str] = set()
    seen: set[str] = set()
    waiting = [module]
    while waiting:
        current = waiting.pop()
        path = _platform_file(current)
        if current in seen or path is None:
            continue
        seen.add(current)
        for node in ast.parse(path.read_text(), str(path)).body:
            named: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                named = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            elif isinstance(node, ast.Import):
                named = [a.name for a in node.names]
            for name in named:
                if not _ours(_top(name)):
                    continue
                if _top(name) == _top(module):
                    waiting.append(name)
                else:
                    found.add(_top(name))
    return frozenset(found)


class Cut:
    """The app's files with what needs a left-out package taken out.

    Imports, definitions and assignments run only when a kept line or a recipe
    uses them, so a file a set doesn't use isn't loaded for it. Calls and other
    statements of a file are its connections: they run when the file is loaded,
    and only where the files they come from load within the set. What a module
    itself imports is never cut: that is what ``Watch`` sees.
    """

    def __init__(self, allowed: Callable[[str], bool]) -> None:
        self.allowed = allowed
        self.done: dict[str, types.ModuleType] = {}
        #: What was left out, as ``file:line``.
        self.left_out: list[str] = []
        #: Per file, the names that were left out and those not yet run.
        self.dropped: dict[str, set[str]] = {}
        self.pending: dict[str, dict[str, Callable[[], None]]] = {}
        #: Per file, the names it takes from another cut file.
        self.taken: dict[str, dict[str, tuple[str, str]]] = {}
        #: Per file, the names bound to a module's ``require_bound``.
        self.checks: dict[str, set[str]] = {}
        #: Per file, the platform file behind each imported name.
        self.platform: dict[str, dict[str, str]] = {}

    def load(self, module: str) -> types.ModuleType:
        if module in self.done:
            return self.done[module]
        path = _file(module)
        assert path is not None, module
        tree = ast.parse(path.read_text(), str(path))
        made = types.ModuleType(module)
        made.__file__ = str(path)
        made.__package__ = module.rpartition(".")[0]
        self.done[module] = made
        sys.modules[module] = made
        parent, _, leaf = module.rpartition(".")
        setattr(importlib.import_module(parent), leaf, made)
        self.dropped[module] = set()
        self.pending[module] = {}
        self.taken[module] = {}
        self.checks[module] = set()
        self.platform[module] = {}
        for node in tree.body:
            self._statement(node, made.__dict__, str(path))
        return made

    def need(self, module: str, node: ast.AST) -> None:
        """Run what ``node`` reads and the file has not run yet."""
        space = self.load(module).__dict__
        read, _, attributes = _names(node)
        for name in read:
            self._get(module, name)
        for name, attribute in attributes:
            held = space.get(name)
            if isinstance(held, types.ModuleType) and held.__name__ in self.done:
                self._get(held.__name__, attribute)

    def _get(self, module: str, name: str) -> None:
        if thunk := self.pending[module].pop(name, None):
            thunk()

    def _fine(
        self, node: ast.AST, space: dict[str, Any], connection: bool = False
    ) -> bool:
        module = space["__name__"]
        read, imported, attributes = _names(node)
        if any(_ours(name) and not self.allowed(name) for name in imported):
            return False
        if read & self.dropped[module]:
            return False
        if connection:
            for name in read & set(self.platform[module]):
                reached = _reaches(self.platform[module][name])
                if any(not self.allowed(package) for package in reached):
                    return False
        for name in read & set(self.taken[module]):
            source, what = self.taken[module][name]
            self.load(source)
            if what in self.dropped[source]:
                return False
        for name, attribute in attributes:
            self._get(module, name)
            held = space.get(name)
            if (
                isinstance(held, types.ModuleType)
                and held.__name__ in self.done
                and attribute in self.dropped[held.__name__]
            ):
                return False
        return True

    def _run(self, node: ast.stmt, space: dict[str, Any], path: str) -> None:
        unit = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
        flags = 0x1000000  # postponed annotations, as the files declare
        exec(  # noqa: S102
            compile(unit, path, "exec", flags=flags, dont_inherit=True), space
        )

    def _later(
        self, names: list[str], node: ast.stmt, space: dict[str, Any], path: str
    ) -> None:
        def run() -> None:
            self.need(space["__name__"], node)
            self._run(node, space, path)

        for name in names:
            self.pending[space["__name__"]][name] = run

    def _leave(self, node: ast.AST, space: dict[str, Any], path: str) -> None:
        if isinstance(node, ast.stmt):
            self.dropped[space["__name__"]] |= set(_targets(node))
        at = f"{Path(path).relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
        self.left_out.append(at)

    def _import(
        self, node: ast.Import | ast.ImportFrom, space: dict[str, Any], path: str
    ) -> None:
        module = space["__name__"]
        source = getattr(node, "module", "") or ""
        for alias in node.names:
            full = f"{source}.{alias.name}" if source else alias.name
            package = _top(source or alias.name)
            bound = alias.asname or (alias.name if source else package)
            if package == "__future__":
                continue
            if _ours(package) and not self.allowed(package):
                self.dropped[module].add(bound)
                continue
            # a link file is there when both its ends are, like the statement
            # that uses it; only link files, so no module's own need is hidden
            held = full if _platform_file(full) else source
            if held.rpartition(".")[2].endswith("_link") and any(
                not self.allowed(p) for p in _reaches(held)
            ):
                self.dropped[module].add(bound)
                continue
            if alias.name == "require_bound":
                self.checks[module].add(bound)
            if _ours(package) and source:
                self.platform[module][bound] = full if _platform_file(full) else source
            one: ast.stmt = (
                ast.ImportFrom(module=source, names=[alias], level=0)
                if source
                else ast.Import(names=[alias])
            )
            ast.copy_location(one, node)

            def run(
                one: ast.stmt = one,
                bound: str = bound,
                full: str = full,
                source: str = source,
                what: str = alias.name,
            ) -> None:
                if source and _cut_here(full):
                    space[bound] = self.load(full)
                elif _cut_here(source):
                    self._get_from(source, what, space, bound)
                else:
                    self._run(one, space, path)

            if _cut_here(source) and alias.name in _LISTS:
                self.dropped[module].add(bound)  # never made from the files
                continue
            if _cut_here(source) and not _cut_here(full):
                self.taken[module][bound] = (source, alias.name)
            self.pending[module][bound] = run
            # ``as _name``: imported for what it declares, never read by name
            if (alias.asname or "").startswith("_") and all(
                self.allowed(p)
                for p in _reaches(full if _platform_file(full) else source)
            ):
                self._get(module, bound)

    def _get_from(
        self, source: str, what: str, space: dict[str, Any], bound: str
    ) -> None:
        held = self.load(source)
        self._get(source, what)
        space[bound] = getattr(held, what)

    def _filtered(self, value: ast.expr, space: dict[str, Any]) -> ast.expr | None:
        """A list, tuple or union with the left-out entries taken away."""
        if isinstance(value, ast.List | ast.Tuple):
            kept = [e for e in value.elts if self._fine(e, space)]
            return type(value)(elts=kept, ctx=ast.Load())
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr):
            sides = [s for s in (value.left, value.right) if self._fine(s, space)]
            if len(sides) < 2:
                return sides[0] if sides else None
        return value if self._fine(value, space) else None

    def _statement(self, node: ast.stmt, space: dict[str, Any], path: str) -> None:
        if isinstance(node, ast.Import | ast.ImportFrom):
            self._import(node, space, path)
            return
        names = _targets(node)
        if _LISTS & set(names):
            return  # the module lists and the spec: made here, from recipes
        if isinstance(node, ast.FunctionDef) and node.name.startswith("install"):
            body = self._body(node.body, space, path)
            made = ast.FunctionDef(
                name=node.name,
                args=node.args,
                body=body or [ast.copy_location(ast.Pass(), node)],
                decorator_list=node.decorator_list,
                returns=None,
                type_params=[],
            )
            node = ast.copy_location(made, node)
            ast.fix_missing_locations(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            value = self._filtered(node.value, space)
            if value is None:
                self._leave(node, space, path)
                return
            ast.copy_location(value, node.value)
            node.value = value
            ast.fix_missing_locations(node)
        elif not names and _names(node)[0] & _LISTS:
            return  # a call over the whole list: made again over the set's own
        elif not self._fine(node, space, connection=not names):
            self._leave(node, space, path)
            return
        if names:
            self._later(names, node, space, path)
            return
        self.need(space["__name__"], node)
        self._run(node, space, path)

    def _body(
        self, body: list[ast.stmt], space: dict[str, Any], path: str
    ) -> list[ast.stmt]:
        """An ``install`` function's lines, each kept or left out by itself."""
        dropped = self.dropped[space["__name__"]]
        before = set(dropped)
        kept = []
        cut_above = False
        for line in body:
            # "is everything connected?" is not asked once a line that
            # connects has gone; where all are kept, it is
            if (
                cut_above
                and isinstance(line, ast.Expr)
                and isinstance(line.value, ast.Call)
                and isinstance(line.value.func, ast.Name)
                and line.value.func.id in self.checks[space["__name__"]]
            ):
                self._leave(line, space, path)
                continue
            if isinstance(line, ast.Import | ast.ImportFrom):
                _, imported, _ = _names(line)
                if all(self.allowed(p) for p in imported if _ours(p)):
                    kept.append(line)
                else:
                    dropped |= {a.asname or _top(a.name) for a in line.names}
                    cut_above = True
            elif self._fine(line, space, connection=True):
                kept.append(line)
            else:
                dropped |= set(_targets(line))
                self._leave(line, space, path)
                cut_above = True
        self.dropped[space["__name__"]] = before
        return kept


# ── What the whole app declares ────────────────────────────────────────────


def _literals(module: str) -> list[ast.expr]:
    """The entries of the file's module lists."""
    path = _file(module)
    assert path is not None
    out: list[ast.expr] = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        value = None
        if isinstance(node, ast.Assign | ast.AnnAssign) and set(_targets(node)) & {
            "MODULES",
            "_modules",
            "modules",
        }:
            value = node.value
        elif isinstance(node, ast.keyword) and node.arg == "modules":
            value = node.value
        if isinstance(value, ast.List | ast.Tuple):
            out += [e.value if isinstance(e, ast.Starred) else e for e in value.elts]
    return out


def _packages(module: str, expression: ast.AST, seen: set[tuple[str, str]]) -> set[str]:
    """The platform packages an expression of this file reaches."""
    path = _file(module)
    assert path is not None
    tree = ast.parse(path.read_text(), str(path))
    imports: dict[str, tuple[str, str]] = {}
    local: dict[str, ast.stmt] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imports[alias.asname or alias.name] = (node.module or "", alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or _top(alias.name)] = (alias.name, "")
        for name in _targets(node):
            local[name] = node
    read, found, attributes = _names(expression)
    found = {p for p in found if _ours(p)}
    for name in read:
        if (module, name) in seen:
            continue
        seen.add((module, name))
        if name in imports:
            source, what = imports[name]
            child = f"{source}.{what}"
            if _ours(_top(source)):
                found.add(_top(source))
            elif _cut_here(child):
                for held, attribute in attributes:
                    if held == name:
                        found |= _packages(child, _name(attribute), seen)
            elif _cut_here(source):
                found |= _packages(source, _name(what), seen)
        elif name in local:
            node = local[name]
            value = getattr(node, "value", None)
            found |= _packages(module, value if value is not None else node, seen)
    return found


def _name(name: str) -> ast.expr:
    return ast.Name(id=name, ctx=ast.Load())


def _manifests_in(value: Any) -> Iterable[Any]:
    from dotmac_kernel.features import FeatureManifest
    from dotmac_kernel.modules import ModuleManifest

    if isinstance(value, ModuleManifest | FeatureManifest):
        yield value
    elif isinstance(value, list | tuple | types.GeneratorType):
        for item in value:
            yield from _manifests_in(item)


def _code(manifest: Any) -> str:
    return str(getattr(manifest, "code", None) or manifest.name)


def declared() -> dict[str, Any]:
    """Imports the whole app."""
    spec = importlib.import_module(_EXAMPLE).assembly
    codes = {_code(m) for m in spec.modules}
    recipes: dict[str, tuple[str, str]] = {}
    swaps = sys.modules[_EXAMPLE].__dict__.get("_swapped", {})
    by_object = {
        id(value): (_EXAMPLE, name)
        for name, value in vars(sys.modules[_EXAMPLE]).items()
    }
    for code, manifest in swaps.items():
        recipes[code] = by_object[id(manifest)]
    for module in (_REFERENCE, "app.example.modules", "app.example.portal", _EXAMPLE):
        space = vars(sys.modules[module])
        for entry in _literals(module):
            read = _names(entry)[0]
            if read & {"reference", "_extra", "portal"}:
                continue  # lists already read, passed on
            source = ast.unparse(entry)
            value = eval(source, dict(space))  # noqa: S307
            for manifest in _manifests_in(value):
                if _code(manifest) in codes:
                    recipes.setdefault(_code(manifest), (module, source))
    needs = {
        code: sorted(_packages(module, ast.parse(source, mode="eval").body, set()))
        for code, (module, source) in recipes.items()
    }
    # what the app itself adds, and joins wherever what it connects is there
    own = {
        code
        for code, (module, source) in recipes.items()
        if module != _REFERENCE
        and (module != "app.example.modules")
        and (module == "app.example.portal" or source.partition(".")[0] != source)
    }
    own |= {
        code
        for code, (module, source) in recipes.items()
        if module == _EXAMPLE and code.startswith("example_")
    }
    own -= {code for code in own if f"dotmac_{code}" in needs[code]}  # a module
    codes_of: dict[str, list[str]] = {}
    for code, packages in needs.items():
        if f"dotmac_{code}" in packages:
            codes_of.setdefault(f"dotmac_{code}", []).append(code)
    pages = [c for c in recipes if recipes[c][0] == "app.example.portal" and needs[c]]
    connections = {}
    for code in own:
        if recipes[code][0] == "app.example.portal" and not needs[code]:
            connections[code] = pages  # a sign-in opens the portal's pages
        else:
            connections[code] = [
                c for p in needs[code] for c in codes_of.get(p, ()) if c != code
            ]
    return {
        "connections": connections,
        "recipes": recipes,
        "packages": needs,
        "unread": sorted(codes - set(recipes)),
        "host": {
            "roles": [role.code for role in spec.role_definitions],
            "grants": sorted(
                [grant.role_code, grant.permission_code]
                for profile in spec.role_grant_profiles
                for grant in profile.grants
            ),
            "planes": [
                [s.module, [p.value for p in s.planes]] for s in spec.module_planes
            ],
        },
    }


# ── One set, in a process that has not seen the app ────────────────────────


def _optional_read() -> bool:
    """Whether the import now running was asked by the kernel's
    ``read_declarations`` itself: the nearest frame outside importlib."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename in (__file__,):
        frame = frame.f_back
    while frame is not None and "importlib" in frame.f_code.co_filename:
        frame = frame.f_back
    return (
        frame is not None
        and frame.f_code.co_name == "read_declarations"
        and frame.f_globals.get("__name__") == "dotmac_kernel.doctype"
    )


class Watch(importlib.abc.MetaPathFinder):
    """Notes the first import of each package the set does not hold, and the
    line that asked for it. ``absent`` ones are not there at all."""

    def __init__(self, held_out: Iterable[str], absent: Iterable[str] = ()) -> None:
        self.held_out = set(held_out)
        self.absent = set(absent)
        self.seen: dict[str, dict[str, Any]] = {}

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> None:
        package = _top(name)
        if package not in self.held_out:
            return None
        if _optional_read():
            # the kernel tries and carries on without it: not there, not asked
            raise ModuleNotFoundError(f"{name} is not in this set", name=name)
        if package not in self.seen:
            self.seen[package] = {"package": package, **self._asker(name)}
        if package in self.absent:
            raise ModuleNotFoundError(f"{name} is not installed", name=name)
        return None

    def _asker(self, name: str) -> dict[str, Any]:
        frame = sys._getframe(2)
        through = ""
        found: dict[str, Any] | None = None
        while frame is not None:
            file = frame.f_code.co_filename
            if file.startswith(str(ROOT)) and file != __file__:
                where = Path(file).relative_to(ROOT)
                parts = where.parts
                owner = parts[3] if parts[0] == "packages" else ""
                if found and str(where) != found["file"]:
                    return {**found, "via": f"{where}:{frame.f_lineno}"}
                if owner not in self.held_out and not found:
                    found = {
                        "file": str(where),
                        "line": frame.f_lineno,
                        "asked": name,
                        "through": through,
                    }
                through = through or owner
            frame = frame.f_back
        return found or {"file": "", "line": 0, "asked": name, "through": through}


def install_watch(packages: dict[str, list[str]], case: dict[str, Any]) -> Watch:
    """``packages``: code to what its manifest needs."""
    every = {p for needs in packages.values() for p in needs}
    held = {p for code in case["modules"] for p in packages.get(code, ())}
    gone = every - held
    absent = gone if case.get("absent") else set()
    watch = Watch(gone, absent)
    sys.meta_path.insert(0, watch)
    return watch


def build(listed: dict[str, Any], case: dict[str, Any], watch: Watch) -> Any:
    """The web app of one set."""
    codes = set(case["modules"])
    cut = Cut(lambda package: package not in watch.held_out)
    held: dict[str, Any] = {}

    variants = listed.get("variants", {}).get(case["name"], {})

    def make(code: str) -> None:
        if ref := variants.get(code):
            where, _, name = ref.partition(":")
            held[code] = getattr(importlib.import_module(where), name)
            return
        module, source = listed["recipes"][code]
        cut.need(module, ast.parse(source, mode="eval"))
        space = dict(vars(cut.load(module)))
        for manifest in _manifests_in(eval(source, space)):  # noqa: S307
            if _code(manifest) == code:
                held[code] = manifest
                return
        raise LookupError(f"{module}: {source} gives no module {code}")

    wanted = [code for code in listed["recipes"] if code in codes]
    # as the app does it: its reference modules first (the kernel's places among
    # them), then what the example connects and adds
    cut.load(_REFERENCE)
    for code in wanted:
        if listed["recipes"][code][0] == _REFERENCE:
            make(code)
    cut.load("app.example.portal")
    cut.load(_EXAMPLE)
    for code in wanted:
        if code not in held:
            make(code)
    # a set short of a module would start and prove less than it says
    if missing := sorted(codes - set(held)):
        raise LookupError(f"no recipe, or not made: {', '.join(missing)}")
    modules = list(held.values())
    # the integrator's part only in a set that holds it
    if cut.allowed("dotmac_integration"):
        _asked_of_outside(modules)
    return _compose(cut, listed, codes, modules)


def _asked_of_outside(modules: list[Any]) -> None:
    """``app.example.assembly``'s ``install_capability_contracts``, over the
    set's modules instead of the whole list."""
    importlib.import_module("app.example.capabilities").install(modules)


def _example_public_paths(cut: Cut) -> set[str]:
    """The public paths the example's own assembly adds to the reference's: the
    operands of its ``public_route_paths`` that the set has."""
    path = _file(_EXAMPLE)
    assert path is not None
    said = next(
        keyword.value
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.Assign) and "assembly" in _targets(node)
        for keyword in getattr(node.value, "keywords", ())
        if keyword.arg == "public_route_paths"
    )
    space = vars(cut.load(_EXAMPLE))
    found: set[str] = set()
    waiting = [said]
    while waiting:
        value = waiting.pop()
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr):
            waiting += [value.left, value.right]
        elif "reference" not in _names(value)[0] and cut._fine(value, space):
            cut.need(_EXAMPLE, value)
            unit = ast.fix_missing_locations(ast.Expression(body=value))
            found |= set(eval(compile(unit, str(path), "eval"), space))  # noqa: S307
    return found


def _compose(
    cut: Cut, listed: dict[str, Any], codes: set[str], modules: list[Any]
) -> Any:
    """``app.assembly``'s own arguments, less what belongs to left-out modules."""
    from dataclasses import replace as changed

    from dotmac_kernel import create_app
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.effective_routes import iter_effective_routes
    from dotmac_kernel.permission_provisioning import (
        RoleDefinition,
        RoleGrant,
        RoleGrantProfile,
    )
    from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
    from dotmac_kernel.web_surfaces import TemplateRef

    reference = cut.load(_REFERENCE)
    portal = cut.load("app.example.portal")
    path = _file(_REFERENCE)
    assert path is not None
    call = next(
        node.value
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.Assign) and "assembly" in _targets(node)
    )
    assert isinstance(call, ast.Call)
    ours = {"modules", "role_definitions", "role_grant_profiles", "module_planes"}
    space = vars(reference)
    arguments: dict[str, Any] = {}
    for keyword in call.keywords:
        if keyword.arg in ours:
            continue
        value = cut._filtered(keyword.value, space)
        if value is None:
            continue
        cut.need(_REFERENCE, value)
        unit = ast.fix_missing_locations(ast.Expression(body=value))
        arguments[str(keyword.arg)] = eval(  # noqa: S307
            compile(unit, str(path), "eval"), space
        )

    def reachable(facet: Any) -> bool:
        routes = (*facet.entry_routes, facet.login_route, facet.logout_route)
        return all(
            r.module in codes or r.module == "kernel_platform"
            for r in routes
            if r is not None
        )

    for name in ("web_facets", "authentication_profiles"):
        cut.need("app.example.portal", ast.Name(id=name, ctx=ast.Load()))
    facets = [*arguments["web_facets"], *getattr(portal, "web_facets", ())]
    arguments["web_facets"] = tuple(f for f in facets if reachable(f))
    # the example opens its paths for all it holds: here only those that a
    # module of the set declares (a declared path nobody opened is still refused)
    declared_paths = {
        route.path
        for manifest in modules
        for public in getattr(manifest, "public_routes", ())
        for route in iter_effective_routes(public.router.routes)
    }
    arguments["public_route_paths"] = arguments["public_route_paths"] | frozenset(
        _example_public_paths(cut) & declared_paths
    )
    if "portal" not in codes:
        # the app gives its portals the portal module's shell; without that
        # module they have the kernel's plain one
        arguments["web_facets"] = tuple(
            changed(f, shell=TemplateRef("layouts/portal.html"))
            if f.shell == TemplateRef("portal/shell.html")
            else f
            for f in arguments["web_facets"]
        )
    arguments["authentication_profiles"] = (
        *arguments["authentication_profiles"],
        *getattr(portal, "authentication_profiles", ()),
    )
    used = {f.authentication_profile for f in arguments["web_facets"]}
    arguments["authentication_profiles"] = tuple(
        p for p in arguments["authentication_profiles"] if p.code in used
    )
    for name in ("platform_api_modules", "platform_web_modules"):
        if name in arguments:
            arguments[name] = frozenset(arguments[name]) & codes
    permissions = {p.code for m in modules for p in m.permissions}
    grants = [
        (role, right)
        for role, right in listed["host"]["grants"]
        if right in permissions
    ]
    spec = ProductAssemblySpec(
        **arguments,
        modules=modules,
        role_definitions=tuple(
            RoleDefinition(code) for code in listed["host"]["roles"]
        ),
        role_grant_profiles=(
            RoleGrantProfile(
                code="combination",
                version=1,
                grants=tuple(RoleGrant(*pair) for pair in grants),
            ),
        ),
        module_planes=tuple(
            ModulePlaneSelection(
                module=module, planes=tuple(ModulePlane(p) for p in planes)
            )
            for module, planes in listed["host"]["planes"]
            if module in codes
        ),
    )
    app = create_app(spec)
    pages = getattr(app.state, "web_surface_registry", None)
    if pages and any(s.owner == "staff_workspace" for s in pages.surfaces):
        importlib.import_module("dotmac_staff_workspace.install").install_workspace(app)
    return app
