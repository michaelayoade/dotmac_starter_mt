#!/usr/bin/env python3
"""What the tests stand on has to exist, found without running one.

    python scripts/test_names.py [root] [--unjudged]

Every test file (``tests/`` and ``packages/*/tests/``) is read by syntax for

* ``import`` a name imported from this repository that isn't there;
* ``patch`` the target of ``monkeypatch.setattr``/``delattr``, ``patch`` or
  ``patch.object`` that isn't there, also when the module comes to a helper as
  an argument;
* ``fixture`` a fixture asked for by name that nothing in reach defines;
* ``call`` a call of a helper of the tests with arguments it doesn't take;
* ``product-call`` a call of a product function or class with arguments it
  doesn't take, also through a helper that hands its ``**`` words on. The
  signature is the imported object's own (``app`` and ``packages``; elsewhere
  as written); a mapped row takes the names its class has. A method called on
  a value of the test's own is not identified, only counted.

A name is looked up in the source first. Only when the source says it is
missing, or can't say, is the PRODUCT module imported to confirm it; a test
module is never imported and nothing is called. What can't be judged this way
is counted by reason (``--unjudged`` names each place). There is no list of
exceptions. Stand-ins' own keyword arguments (``SimpleNamespace``, fake
classes) are not judged. A module patched into ``sys.modules`` is not followed.

Exit 0: nothing found. Exit 1: something found, each on its own line.
Exit 2: the script couldn't do its job.
"""

from __future__ import annotations

import ast
import enum
import importlib
import importlib.abc
import importlib.util
import inspect
import logging
import os
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Final
from unittest.mock import MagicMock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
# not "alembic": that name is the outside package, the folder holds revisions
FOLDERS: Final = ("app", "tests", "scripts", "tools", "example_control")
FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES: Final = (*FUNCTIONS, ast.Lambda)
BUILTIN_FIXTURES: Final = frozenset(
    """request monkeypatch tmp_path tmp_path_factory tmpdir tmpdir_factory capsys
    capsysbinary capfd capfdbinary caplog recwarn pytestconfig record_property
    record_testsuite_property record_xml_attribute cache doctest_namespace
    pytester testdir linecomp LineMatcher""".split()
)


@dataclass(frozen=True)
class Finding:
    kind: str
    path: str
    line: int
    name: str
    said: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} [{self.kind}] {self.name}: {self.said}"


# -- What a module binds ------------------------------------------------------


def _bindings(body: list[ast.stmt]) -> Iterator[tuple[str, Any]]:
    """(name, binding) of a module's or class's own level, inside blocks too.

    A binding is the ``def``/``class`` node, ``("import", module, name)`` or
    ``("value", expression or None)``.
    """
    for node in body:
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            yield node.name, node
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    yield alias.asname, ("import", alias.name, None)
                else:
                    top = alias.name.split(".")[0]
                    yield top, ("import", top, None)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                yield alias.asname or alias.name, ("from", node, alias.name)
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Tuple)
            and isinstance(node.value, ast.Tuple)
            and len(node.targets[0].elts) == len(node.value.elts)
        ):
            for target, value in zip(
                node.targets[0].elts, node.value.elts, strict=True
            ):
                if isinstance(target, ast.Name):
                    yield target.id, ("value", value)
        else:
            value = getattr(node, "value", None)
            single = isinstance(node, ast.Assign | ast.AnnAssign)
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    yield from _bindings([child])
                elif isinstance(child, ast.expr):
                    for name in ast.walk(child):
                        if isinstance(name, ast.Name) and isinstance(
                            name.ctx, ast.Store
                        ):
                            yield name.id, ("value", value if single else None)
                else:
                    yield from _bindings(getattr(child, "body", []))


class Source:
    """One module of the repository."""

    def __init__(self, name: str, path: Path | None, is_test: bool) -> None:
        self.name = name
        self.path = path  # None: a folder without __init__
        self.is_test = is_test
        self.is_package = path is None or path.name == "__init__.py"
        self._tree: ast.Module | None = None
        self._names: dict[str, Any] | None = None
        self.stars: list[ast.ImportFrom] = []
        self.dynamic = False
        self.broken: str | None = None

    @property
    def package(self) -> str:
        return self.name if self.is_package else self.name.rpartition(".")[0]

    @property
    def tree(self) -> ast.Module:
        if self._tree is None:
            try:
                text = self.path.read_text("utf-8") if self.path else ""
                self._tree = ast.parse(text)
            except (SyntaxError, UnicodeDecodeError) as error:
                self.broken = str(error)
                self._tree = ast.parse("")
        return self._tree

    @property
    def names(self) -> dict[str, Any]:
        if self._names is None:
            found: dict[str, Any] = {}
            for name, binding in _bindings(self.tree.body):
                if name == "*":
                    self.stars.append(binding[1])
                else:
                    found[name] = binding
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Global):
                    for name in node.names:
                        found.setdefault(name, ("value", None))
            self.dynamic = "__getattr__" in found
            self._names = found
        return self._names


def _has(owner: Any, name: str) -> bool | None:
    """hasattr that says None when asking itself fails."""
    try:
        getattr(owner, name)
    except AttributeError:
        return False
    except Exception:
        return None
    return True


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.modules: dict[str, Source] = {}
        self.import_failures: dict[str, str] = {}
        self.imported: set[str] = set()
        for base in sorted(root.glob("packages/*/src")):
            self._add(base, base, is_test=False)
        for base in sorted(root.glob("tools/*")):
            if (base / "pyproject.toml").is_file():
                self._add(base, base, is_test=False)
        for folder in FOLDERS:
            self._add(root, root / folder, is_test=folder == "tests")
        for folder in sorted(root.glob("packages/*/tests")):
            self._add(root, folder, is_test=True)
        for path in root.glob("*.py"):
            self.modules[path.stem] = Source(path.stem, path, path.stem == "conftest")
        self.tops = {name.split(".")[0] for name in self.modules}

    def _add(self, base: Path, folder: Path, *, is_test: bool) -> None:
        for path in sorted(folder.rglob("*.py")):
            parts = list(path.relative_to(base).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            for stop in range(1, len(parts)):
                name = ".".join(parts[:stop])
                if name not in self.modules:
                    self.modules[name] = Source(name, None, is_test)
            name = ".".join(parts)
            self.modules[name] = Source(name, path, is_test)

    def test_modules(self) -> list[Source]:
        return [
            m
            for _, m in sorted(self.modules.items())
            if m.is_test and m.path and ".fixtures." not in f".{m.name}."
        ]

    def absolute(self, node: ast.ImportFrom, module: Source) -> str:
        source = node.module or ""
        if node.level:
            parts = module.package.split(".")
            parts = parts[: len(parts) - node.level + 1]
            return ".".join([*parts, *([source] if source else [])])
        return self.sibling(source, module)

    def sibling(self, source: str, module: Source) -> str:
        """The neighbour of a test module that a bare name can mean.

        pytest puts a folder without ``__init__`` on the path, so there the
        bare name works; in a package it doesn't (``imports`` says so), and the
        neighbour is still what was meant.
        """
        if module.is_test and source and source.split(".")[0] not in FOLDERS:
            near = f"{module.package}.{source}"
            if near in self.modules:
                return near
        return source

    def bare(self, source: str, module: Source) -> bool:
        """A bare import of a neighbour from inside a package."""
        if not source or self.sibling(source, module) == source:
            return False
        folder = self.modules.get(module.package)
        return folder is not None and folder.path is not None

    def ours(self, name: str) -> bool:
        top = name.split(".")[0]
        return top in self.tops or top.startswith("dotmac_")

    # -- the product, imported only to confirm -------------------------------

    def product(self, name: str) -> Any | None:
        """The imported PRODUCT module; None when it can't or mustn't be."""
        source = self.modules.get(name)
        if (source is not None and source.is_test) or "tests" in name.split("."):
            return None
        if name in self.import_failures:
            return None
        try:
            found = importlib.import_module(name)
        except KeyboardInterrupt:
            raise
        except BaseException as error:
            self.import_failures[name] = f"{type(error).__name__}: {error}"[:200]
            return None
        self.imported.add(name)
        return found

    def has_module(self, name: str) -> bool | None:
        if name in self.modules:
            return True
        parent, _, leaf = name.rpartition(".")
        if parent and leaf.startswith("_"):
            compiled = self.root.glob(f"packages/*/src/{parent.replace('.', '/')}")
            if any(
                next(folder.parent.parent.rglob("Cargo.toml"), None)
                for folder in compiled
            ):
                return None
        try:
            return importlib.util.find_spec(name) is not None
        except ModuleNotFoundError as error:
            missing = error.name or ""
            return False if name.startswith(missing) else None
        except BaseException:
            return None

    # -- looking a name up ----------------------------------------------------

    def member(self, module: str, name: str, seen: frozenset[str] = frozenset()) -> Any:
        """What ``module.name`` is.

        ("module", m) | ("def", module, node) | ("value", module, expr) |
        ("external", dotted) | ("missing",) | ("unknown", why)
        """
        source = self.modules.get(module)
        if source is None:
            return ("external", f"{module}.{name}")
        key = f"{module}.{name}"
        if key in seen:
            return ("unknown", "a circle of imports")
        seen = seen | {key}
        binding = source.names.get(name)
        if isinstance(binding, ast.AST):
            return ("def", source, binding)
        if binding is not None:
            if binding[0] == "value":
                return ("value", source, binding[1])
            if binding[0] == "import":
                return self.module_or_external(self.sibling(binding[1], source))
            origin = self.absolute(binding[1], source)
            if origin not in self.modules:
                return ("external", f"{origin}.{binding[2]}")
            if f"{origin}.{binding[2]}" in self.modules and origin == module:
                return ("module", f"{origin}.{binding[2]}")
            found = self.member(origin, binding[2], seen)
            if found[0] == "missing" and key in self.modules:
                return ("module", key)
            return found
        if key in self.modules:
            return ("module", key)
        for star in source.stars:
            origin = self.absolute(star, source)
            if origin not in self.modules:
                return ("unknown", "a * import from outside")
            found = self.member(origin, name, seen)
            if found[0] != "missing":
                return found
        if name.startswith("__") and name.endswith("__"):
            return ("unknown", "a dunder")
        # The source says no (or can't say): ask the product itself.
        if not source.is_test:
            loaded = self.product(module)
            if loaded is None:
                return ("unknown", f"{module} does not import here")
            there = _has(loaded, name)
            if there is None:
                return ("unknown", "the module answers this name only when composed")
            if there:
                return ("unknown", f"{name} is only made when {module} is imported")
            if self.has_module(key):
                return ("external", key)
            return ("missing",)
        if source.dynamic:
            return ("unknown", "__getattr__ in a test module")
        return ("missing",)

    def module_or_external(self, name: str) -> Any:
        return ("module", name) if name in self.modules else ("external", name)

    def class_member(self, found: Any, name: str, seen: int = 0) -> Any:
        """What ``name`` is on a class found by ``member``."""
        _, source, node = found
        if not isinstance(node, ast.ClassDef):
            return ("unknown", "an attribute of a function")
        for bound, binding in _bindings(node.body):
            if bound == name:
                if isinstance(binding, ast.AST):
                    return ("def", source, binding)
                return ("value", source, None)
        if not source.is_test:
            loaded = self.product(source.name)
            cls = getattr(loaded, node.name, None)
            if cls is None:
                return ("unknown", f"class {node.name} can't be loaded")
            if _has(cls, name) is not False or name in getattr(
                cls, "__annotations__", {}
            ):
                return ("value", source, None)
            return ("missing",)
        unsure = False
        for base in node.bases:
            owner = self.expression(base, Scope(source, {}))
            if owner is None or owner[0] != "def" or seen > 5:
                unsure = unsure or not (
                    isinstance(base, ast.Name) and base.id == "object"
                )
                continue
            inner = self.class_member(owner, name, seen + 1)
            if inner[0] != "missing":
                return inner
        return ("unknown", "a base class from outside") if unsure else ("missing",)

    def attribute(self, found: Any, name: str) -> Any:
        if found[0] == "module":
            return self.member(found[1], name)
        if found[0] == "def":
            return self.class_member(found, name)
        if found[0] == "external":
            return ("external", f"{found[1]}.{name}")
        return ("unknown", "an attribute of a value")

    def expression(self, node: ast.expr, scope: Scope) -> Any | None:
        """What an expression names; None when it is a value of the test's own."""
        if isinstance(node, ast.Name):
            return scope.lookup(node.id, self)
        if isinstance(node, ast.Attribute):
            owner = self.expression(node.value, scope)
            if owner is None or owner[0] in ("unknown", "value", "missing"):
                return None
            return self.attribute(owner, node.attr)
        if isinstance(node, ast.Call) and node.args:
            called = ast.unparse(node.func)
            first = node.args[0]
            if called.endswith("import_module") and isinstance(first, ast.Constant):
                return self.module_or_external(str(first.value))
        return None


@dataclass
class Scope:
    """The names in reach at one place of a module."""

    source: Source
    local: dict[str, Any]  # name -> resolved, or None: a value of the test's own

    def lookup(self, name: str, repository: Repository) -> Any | None:
        if name in self.local:
            return self.local[name]
        if name in self.source.names:
            found = repository.member(self.source.name, name)
            return None if found[0] == "value" else found
        return None


def _own(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a scope, not those of the functions inside it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, SCOPES):
            stack.extend(ast.iter_child_nodes(node))


def _arguments(node: Any) -> list[str]:
    args = node.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return [a.arg for a in every if a is not None]


def _local_scope(
    repository: Repository, node: ast.AST, outer: Scope
) -> tuple[Scope, list[ast.AST]]:
    source = outer.source
    local = dict(outer.local)
    nodes = list(_own(node))
    if isinstance(node, SCOPES):
        local.update(dict.fromkeys(_arguments(node)))
    for child in nodes:
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            local[child.id] = None
    if isinstance(node, ast.Module):
        local = {}
    else:
        for child in nodes:
            if isinstance(child, (*FUNCTIONS, ast.ClassDef)):
                local[child.name] = ("nested", source, child)
    for child in nodes:
        if isinstance(node, ast.Module):
            break
        if isinstance(child, ast.Import):
            for alias in child.names:
                top = alias.asname or alias.name.split(".")[0]
                full = alias.name if alias.asname else top
                local[top] = repository.module_or_external(
                    repository.sibling(full, source)
                )
        elif isinstance(child, ast.ImportFrom):
            origin = repository.absolute(child, source)
            for alias in child.names:
                if origin in repository.modules:
                    found = repository.member(origin, alias.name)
                else:
                    found = ("external", f"{origin}.{alias.name}")
                local[alias.asname or alias.name] = found
    if not isinstance(node, ast.Module):
        # imported and assigned in one scope (x = wrapped(x)): the test's own
        for child in nodes:
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                local[child.id] = None
    scope = Scope(source, local)
    for child in nodes:
        # x = importlib.import_module("...") or x = module_alias
        if (
            isinstance(child, ast.Assign)
            and len(child.targets) == 1
            and isinstance(child.targets[0], ast.Name)
            and isinstance(child.value, ast.Call)
        ):
            found = repository.expression(child.value, scope)
            if found is not None:
                local[child.targets[0].id] = found
    return scope, nodes


def _scopes(
    repository: Repository, source: Source
) -> Iterator[tuple[ast.AST, Scope, list[ast.AST], tuple[ast.AST, ...]]]:
    """Every scope of a module: (node, names in reach, own nodes, parents)."""
    stack: list[tuple[ast.AST, Scope, tuple[ast.AST, ...]]] = [
        (source.tree, Scope(source, {}), ())
    ]
    while stack:
        node, outer, parents = stack.pop()
        scope, nodes = _local_scope(repository, node, outer)
        yield node, scope, nodes, parents
        for child in nodes:
            if isinstance(child, SCOPES):
                stack.append((child, scope, (*parents, node)))


# -- The check ----------------------------------------------------------------


# -- Calls of the product -----------------------------------------------------


def _qualnames(tree: ast.Module) -> dict[int, str]:
    """id of every def and class reachable from the module -> its dotted path."""
    out: dict[int, str] = {}

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
                out[id(node)] = f"{prefix}{node.name}"
                if isinstance(node, ast.ClassDef):
                    walk(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, ast.If | ast.Try | ast.With):
                walk(node.body, prefix)

    walk(tree.body, "")
    return out


def _refused(
    signature: inspect.Signature, positional: int, words: list[str], whole: bool
) -> list[str]:
    """Why Python would refuse the call. ``whole``: nothing is handed over by
    ``*``/``**``, so what is left out can be judged too."""
    parameters = list(signature.parameters.values())
    kinds = inspect.Parameter
    by_place = [
        p
        for p in parameters
        if p.kind in (kinds.POSITIONAL_ONLY, kinds.POSITIONAL_OR_KEYWORD)
    ]
    any_place = any(p.kind is kinds.VAR_POSITIONAL for p in parameters)
    any_word = any(p.kind is kinds.VAR_KEYWORD for p in parameters)
    by_word = {
        p.name
        for p in parameters
        if p.kind in (kinds.POSITIONAL_OR_KEYWORD, kinds.KEYWORD_ONLY)
    }
    said = []
    if not any_place and positional > len(by_place):
        said.append(f"takes {len(by_place)} by position, given {positional}")
    if not any_word:
        said += [f"no argument {w}" for w in words if w not in by_word]
    taken = {
        p.name for p in by_place[:positional] if p.kind is not kinds.POSITIONAL_ONLY
    }
    said += [f"{w} given twice" for w in words if w in taken]
    if whole:
        missing = [
            p.name
            for i, p in enumerate(parameters)
            if p.default is kinds.empty
            and p.kind not in (kinds.VAR_POSITIONAL, kinds.VAR_KEYWORD)
            and not (p in by_place and i < positional)
            and not (p.name in words and p.name in by_word)
        ]
        if missing:
            said.append(f"not given: {', '.join(missing)}")
    return said


def _written(node: Any) -> inspect.Signature:
    """The signature of a def as written, for what is not imported."""
    kinds = inspect.Parameter
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    first_default = len(positional) - len(args.defaults)
    out = [
        kinds(
            a.arg,
            kinds.POSITIONAL_ONLY
            if i < len(args.posonlyargs)
            else kinds.POSITIONAL_OR_KEYWORD,
            default=None if i >= first_default else kinds.empty,
        )
        for i, a in enumerate(positional)
    ]
    if args.vararg:
        out.append(kinds(args.vararg.arg, kinds.VAR_POSITIONAL))
    out += [
        kinds(a.arg, kinds.KEYWORD_ONLY, default=kinds.empty if d is None else None)
        for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    ]
    if args.kwarg:
        out.append(kinds(args.kwarg.arg, kinds.VAR_KEYWORD))
    return inspect.Signature(out)


class Target:
    """What a call of one product object may be given."""

    def __init__(
        self,
        name: str,
        signature: inspect.Signature | None = None,
        row: type | None = None,
        closed: set[str] | None = None,
    ) -> None:
        self.name = name
        self.signature = signature
        self.row = row  # a mapped row: any attribute of the class, no position
        self.closed = closed  # a pydantic model that forbids other words

    def refused(self, positional: int, words: list[str], whole: bool) -> list[str]:
        if self.row is not None:
            said = [f"takes nothing by position, given {positional}"] * bool(positional)
            said += [f"no column {w}" for w in words if not hasattr(self.row, w)]
            return said
        if self.closed is not None:
            return [f"no field {w}" for w in words if w not in self.closed]
        assert self.signature is not None
        return _refused(self.signature, positional, words, whole)


class _Unbuilt(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """A compiled part that isn't built here, stood in for so that the Python
    beside it can be read. Asked last: a built one is used."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def find_spec(self, name: str, path: Any, target: Any = None) -> Any:
        if name.startswith("dotmac_") and name.endswith("._native"):
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        return None

    def exec_module(self, module: Any) -> None:
        self.used.add(module.__name__)
        module.__getattr__ = lambda name: MagicMock(name=name)


class Check:
    def __init__(self, repository: Repository) -> None:
        self.repository = repository
        self.findings: set[Finding] = set()
        self.unjudged: set[tuple[str, str]] = set()
        self.counts: Counter[str] = Counter()
        self.tests = repository.test_modules()
        # test function -> [(parameter, attribute, line)] patched on a parameter
        self.through: dict[int, list[tuple[str, str, int, Source]]] = {}
        self.patched: dict[str, set[str]] = {}
        self.targets: dict[int, Target | str] = {}
        self.qualified: dict[str, dict[int, str]] = {}
        self.raising: set[int] = set()
        self.refusing: set[int] = set()
        self.homes: dict[int, str] = {}
        self.inner: dict[int, Scope] = {}

    def path(self, source: Source) -> str:
        assert source.path is not None
        return str(source.path.relative_to(self.repository.root))

    def find(self, kind: str, source: Source, line: int, name: str, said: str) -> None:
        self.findings.add(Finding(kind, self.path(source), line, name, said))

    def skip(self, reason: str, source: Source, line: int, what: str) -> None:
        self.unjudged.add((reason, f"{self.path(source)}:{line} {what}"))

    # imports ------------------------------------------------------------------

    def imports(self, source: Source) -> None:
        repository = self.repository
        forgiven: set[int] = set()
        for node in ast.walk(source.tree):
            if isinstance(node, ast.Try) and any(
                h.type is None or "Error" in ast.unparse(h.type) for h in node.handlers
            ):
                forgiven.update(id(n) for s in node.body for n in ast.walk(s))
        for node in ast.walk(source.tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [repository.sibling(a.name, source) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [repository.absolute(node, source)]
            elif (
                isinstance(node, ast.Call)
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and ast.unparse(node.func).endswith(("import_module", "importorskip"))
            ):
                modules = [str(node.args[0].value)]
                if modules[0].startswith(".") or "importorskip" in ast.unparse(
                    node.func
                ):
                    continue
            else:
                continue
            written: list[str] = []
            if isinstance(node, ast.Import):
                written = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                written = [node.module or ""]
            for bare in written:
                if not repository.bare(bare, source):
                    continue
                if not source.path.name.startswith(("test_", "conftest")):
                    self.skip("a bare import in a helper", source, node.lineno, bare)
                else:
                    self.find(
                        "import",
                        source,
                        node.lineno,
                        bare,
                        "no such module by that name: its folder is a package",
                    )
            for module in modules:
                if not repository.ours(module):
                    continue
                self.counts["imports read"] += 1
                if id(node) in forgiven:
                    self.skip("an import inside try", source, node.lineno, module)
                    continue
                there = repository.has_module(module)
                if there is None:
                    self.skip("a compiled module", source, node.lineno, module)
                elif not there:
                    self.find("import", source, node.lineno, module, "no such module")
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == "*" or module not in repository.modules:
                            continue
                        found = repository.member(module, alias.name)
                        full = f"{module}.{alias.name}"
                        if found[0] == "missing" and not repository.has_module(full):
                            self.find(
                                "import", source, node.lineno, full, "no such name"
                            )
                        elif found[0] == "unknown":
                            self.skip(found[1], source, node.lineno, full)

    # patches ------------------------------------------------------------------

    def dotted(self, text: str, source: Source, line: int) -> None:
        parts = text.split(".")
        repository = self.repository
        self.patched.setdefault(source.name, set()).add(parts[-1])
        if not repository.ours(text):
            self.counts["patches of outside packages"] += 1
            return
        stop = len(parts)
        while stop and ".".join(parts[:stop]) not in repository.modules:
            stop -= 1
        if not stop:
            self.find("patch", source, line, text, "no such module")
            return
        found: Any = ("module", ".".join(parts[:stop]))
        for part in parts[stop:]:
            found = repository.attribute(found, part)
            if found[0] == "missing":
                self.find("patch", source, line, text, f"no {part} there")
                return
            if found[0] == "unknown":
                self.skip(found[1], source, line, text)
                return
        self.counts["patch targets found"] += 1

    def target(
        self, owner: ast.expr, name: str, scope: Scope, line: int, where: str
    ) -> None:
        found = self.repository.expression(owner, scope)
        source = scope.source
        self.patched.setdefault(source.name, set()).add(name)
        what = f"{where}.{name}"
        if found is None:
            self.skip("patch on a value of the test's own", source, line, what)
        elif found[0] == "external":
            self.counts["patches of outside packages"] += 1
        elif found[0] in ("module", "def"):
            inner = self.repository.attribute(found, name)
            if inner[0] == "missing":
                owner_name = found[1] if found[0] == "module" else found[2].name
                self.find("patch", source, line, f"{owner_name}.{name}", "not there")
            elif inner[0] == "unknown":
                self.skip(inner[1], source, line, what)
            else:
                self.counts["patch targets found"] += 1
        elif found[0] == "nested":
            self.skip("patch on a class of the test's own", source, line, what)
        elif found[0] == "missing":
            self.skip("patch on a name reported as missing", source, line, what)
        else:
            self.skip("patch on a value of the test's own", source, line, what)

    def patches(
        self, node: ast.AST, scope: Scope, nodes: list[ast.AST], parents: tuple
    ) -> None:
        source = scope.source
        parameters = _arguments(node) if isinstance(node, SCOPES) else []
        enclosing: dict[int, dict[str, list[ast.expr]]] = {}
        for child in nodes:
            if (
                isinstance(child, ast.For)
                and isinstance(child.target, ast.Name)
                and isinstance(child.iter, ast.Tuple | ast.List)
            ):
                for inner in (n for s in child.body for n in ast.walk(s)):
                    bound = enclosing.setdefault(id(inner), {})
                    bound[child.target.id] = list(child.iter.elts)
        calls = [n for n in nodes if isinstance(n, ast.Call)]
        calls += [
            d
            for n in [node]
            if isinstance(n, FUNCTIONS)
            for d in n.decorator_list
            if isinstance(d, ast.Call)
        ]
        for call in calls:
            loops = enclosing.get(id(call), {})
            func = ast.unparse(call.func)
            leaf = func.split(".")[-1]
            owner_text = func.rpartition(".")[0].lower()
            args = call.args
            keywords = {k.arg: k.value for k in call.keywords}
            lenient = any(
                k in keywords and ast.unparse(keywords[k]) == flag
                for k, flag in (("raising", "False"), ("create", "True"))
            )
            monkey = leaf in ("setattr", "delattr") and (
                "monkeypatch" in owner_text or owner_text in ("mp", "patcher", "m")
            )
            mock_object = func.endswith(("patch.object", "patch.multiple"))
            mock_text = leaf == "patch" and (
                owner_text in ("", "mock", "mocker", "unittest.mock")
            )
            if not (monkey or mock_object or mock_text) or not args:
                continue
            self.counts["patches read"] += 1
            if lenient:
                self.skip("raising=False or create=True", source, call.lineno, func)
                continue
            first = args[0]
            if mock_text or (
                monkey
                and isinstance(first, ast.Constant | ast.JoinedStr)
                and (len(args) < (3 if leaf == "setattr" else 2))
            ):
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    self.dotted(first.value, source, call.lineno)
                else:
                    self.skip(
                        "patch target built at run time", source, call.lineno, func
                    )
                continue
            if func.endswith("patch.multiple"):
                names = [ast.Constant(k) for k in keywords if k]
            else:
                names = args[1:2]
            for name_node in names:
                literals = [name_node]
                if isinstance(name_node, ast.Name) and name_node.id in loops:
                    literals = loops[name_node.id]
                for literal in literals:
                    if not (
                        isinstance(literal, ast.Constant)
                        and isinstance(literal.value, str)
                    ):
                        self.skip(
                            "patched name built at run time",
                            source,
                            call.lineno,
                            func,
                        )
                        continue
                    name = literal.value
                    owners = [first]
                    if isinstance(first, ast.Name) and first.id in loops:
                        owners = loops[first.id]
                    for owner in owners:
                        holder = owner
                        while isinstance(holder, ast.Attribute):
                            holder = holder.value
                        if isinstance(owner, ast.Name) and owner.id in parameters:
                            self.through.setdefault(id(node), []).append(
                                (owner.id, name, call.lineno, source)
                            )
                            continue
                        self.target(owner, name, scope, call.lineno, ast.unparse(owner))

    # calls of helpers ---------------------------------------------------------

    def helper(self, func: ast.expr, scope: Scope) -> tuple[Source, Any] | None:
        found = self.repository.expression(func, scope)
        if found is None and isinstance(func, ast.Name):
            return None
        if found is None or found[0] not in ("def", "nested"):
            return None
        source, node = found[1], found[2]
        if not source.is_test or not isinstance(node, FUNCTIONS):
            return None
        return source, node

    def calls(self, scope: Scope, nodes: list[ast.AST]) -> None:
        source = scope.source
        for call in (n for n in nodes if isinstance(n, ast.Call)):
            helper = self.helper(call.func, scope)
            if helper is None:
                continue
            where, node = helper
            name = f"{where.name}.{node.name}"
            if not all(_keeps_arguments(d) for d in node.decorator_list):
                self.skip("call of a decorated helper", source, call.lineno, name)
                continue
            self.counts["helper calls judged"] += 1
            self.arguments(call, node, name, source)
            self.passed(call, node, scope)

    def arguments(self, call: ast.Call, node: Any, name: str, source: Source) -> None:
        args = node.args
        positional = [a.arg for a in (*args.posonlyargs, *args.args)]
        keyword_only = [a.arg for a in args.kwonlyargs]
        starred = any(isinstance(a, ast.Starred) for a in call.args)
        spread = any(k.arg is None for k in call.keywords)
        given = [k.arg for k in call.keywords if k.arg]
        count = sum(not isinstance(a, ast.Starred) for a in call.args)
        said = []
        if args.vararg is None and count > len(positional):
            said.append(f"takes {len(positional)} by position, given {count}")
        if args.kwarg is None:
            allowed = set(positional[len(args.posonlyargs) :]) | set(keyword_only)
            said += [f"no argument {k}" for k in given if k not in allowed]
        if not starred:
            taken = positional[len(args.posonlyargs) : count]
            said += [f"{k} given twice" for k in given if k in taken]
        if not starred and not spread:
            needed = positional[: len(positional) - len(args.defaults)]
            missing = [p for p in needed[count:] if p not in given]
            missing += [
                a
                for a, default in zip(keyword_only, args.kw_defaults, strict=True)
                if default is None and a not in given
            ]
            if missing:
                said.append(f"not given: {', '.join(missing)}")
        else:
            self.skip("call with * or ** arguments", source, call.lineno, name)
        for reason in said:
            self.find("call", source, call.lineno, name, reason)

    def passed(self, call: ast.Call, node: Any, scope: Scope) -> None:
        """A helper patches a name on what this call hands it."""
        for parameter, name, _, _ in self.through.get(id(node), []):
            positional = [a.arg for a in (*node.args.posonlyargs, *node.args.args)]
            value = next((k.value for k in call.keywords if k.arg == parameter), None)
            if value is None and parameter in positional:
                index = positional.index(parameter)
                if index < len(call.args):
                    value = call.args[index]
            if value is None:
                self.skip(
                    "patch on an argument left to its default",
                    scope.source,
                    call.lineno,
                    f"{node.name}({parameter}).{name}",
                )
            else:
                self.target(value, name, scope, call.lineno, ast.unparse(value))

    def unreached(self, called: set[int]) -> None:
        for key, items in self.through.items():
            if key in called:
                continue
            for parameter, name, line, source in items:
                self.skip(
                    "patch on a parameter nothing calls with a known module",
                    source,
                    line,
                    f"{parameter}.{name}",
                )

    # calls of the product ----------------------------------------------------

    def product_target(self, func: ast.expr, scope: Scope) -> Target | str | None:
        """The product object a call names, why it can't be judged, or None."""
        found = self.repository.expression(func, scope)
        if found is None or found[0] != "def" or found[1].is_test:
            if found is None and isinstance(func, ast.Attribute):
                self.counts["method calls on a value, not identified"] += 1
            return None
        source, node = found[1], found[2]
        if id(node) not in self.targets:
            self.targets[id(node)] = self.load(source, node)
        return self.targets[id(node)]

    def load(self, source: Source, node: Any) -> Target | str:
        names = self.qualified.setdefault(source.name, _qualnames(source.tree))
        path = names.get(id(node))
        if path is None:
            return "a def the module doesn't name"
        name = f"{source.name}.{path}"
        function = isinstance(node, FUNCTIONS)
        if function and not all(_keeps_signature(d) for d in node.decorator_list):
            return "a decorated product function"
        assert source.path is not None
        top = source.path.relative_to(self.repository.root).parts[0]
        if top not in ("app", "packages"):
            if not function or "." in path:
                return "a class or method outside app and packages"
            return Target(name, _written(node))
        found: Any = self.repository.product(source.name)
        if found is None:
            return f"{source.name} does not import here"
        try:
            for part in path.split("."):
                found = getattr(found, part)
            if not isinstance(found, type):
                return Target(name, inspect.signature(found))
            return _class_target(name, found)
        except Exception:  # reported as unjudged
            return "no signature to read"

    def product_call(
        self, call: ast.Call, target: Target, source: Source, words: list[str]
    ) -> None:
        positional = sum(not isinstance(a, ast.Starred) for a in call.args)
        whole = len(words) == sum(k.arg is not None for k in call.keywords) and not (
            any(isinstance(a, ast.Starred) for a in call.args)
            or any(k.arg is None for k in call.keywords)
        )
        for reason in target.refused(positional, words, whole):
            self.find("product-call", source, call.lineno, target.name, reason)

    def product_calls(self, scope: Scope, nodes: list[ast.AST]) -> None:
        source = scope.source
        for call in (n for n in nodes if isinstance(n, ast.Call)):
            target = self.product_target(call.func, scope)
            if target is None:
                continue
            leaf = ast.unparse(call.func).split(".")[-1]
            if isinstance(target, str):
                self.skip(target, source, call.lineno, leaf)
                continue
            if id(call) in self.raising or (
                target.closed is not None and id(call) in self.refusing
            ):
                self.skip("a call meant to raise", source, call.lineno, target.name)
                continue
            if leaf in self.patched.get(source.name, ()):
                self.skip(
                    "a name the test module patches", source, call.lineno, target.name
                )
                continue
            words = [k.arg for k in call.keywords if k.arg]
            spread = any(k.arg is None for k in call.keywords) or any(
                isinstance(a, ast.Starred) for a in call.args
            )
            if spread:
                self.counts["product calls judged in part (* or **)"] += 1
            else:
                self.counts["product calls judged"] += 1
            self.product_call(call, target, source, words)

    def handed_on(
        self, call: ast.Call, node: Any, scope: Scope, depth: int = 0
    ) -> None:
        """A helper hands its ``**`` words on: the product has to take them."""
        kwarg = node.args.kwarg
        if kwarg is None:
            return
        own = {a.arg for a in (*node.args.args, *node.args.kwonlyargs)}
        extra = [k.arg for k in call.keywords if k.arg and k.arg not in own]
        if not extra:
            return
        where = self.repository.modules.get(self.homes.get(id(node), ""))
        inner = self.inner.get(id(node))
        if where is None or inner is None:
            return
        nodes = list(ast.walk(node))
        spreads = [
            (n, value)
            for n in nodes
            if isinstance(n, ast.Call)
            for k in n.keywords
            if k.arg is None
            for value in _merged(k.value)
            if isinstance(value, ast.Name) and value.id == kwarg.arg
        ]
        uses = sum(isinstance(n, ast.Name) and n.id == kwarg.arg for n in nodes)
        if not spreads or uses != len(spreads):
            self.skip(
                "a helper's ** words used otherwise than handed on",
                scope.source,
                call.lineno,
                node.name,
            )
            return
        for forward, _ in spreads:
            words = [*(k.arg for k in forward.keywords if k.arg), *extra]
            words += [
                key.value
                for k in forward.keywords
                if k.arg is None and isinstance(k.value, ast.Dict)
                for key in k.value.keys
                if isinstance(key, ast.Constant) and key.value not in words
            ]
            helper = self.helper(forward.func, inner)
            if helper and depth < 3:
                passed = ast.Call(
                    func=forward.func,
                    args=forward.args,
                    keywords=[
                        ast.keyword(arg=w, value=ast.Constant(None)) for w in words
                    ],
                )
                passed.lineno = call.lineno
                self.handed_on(passed, helper[1], scope, depth + 1)
                continue
            target = self.product_target(forward.func, inner)
            if not isinstance(target, Target):
                self.skip(
                    "a helper's ** words handed to what isn't judged",
                    scope.source,
                    call.lineno,
                    node.name,
                )
                continue
            self.counts["words handed on by a helper, judged"] += 1
            positional = sum(not isinstance(a, ast.Starred) for a in forward.args)
            for reason in target.refused(positional, words, False):
                self.find(
                    "product-call",
                    scope.source,
                    call.lineno,
                    target.name,
                    f"through {node.name}: {reason}",
                )

    # fixtures -----------------------------------------------------------------

    def fixture_of(self, source: Source, name: str) -> tuple[str, Any] | None:
        """(kind, data) when binding ``name`` of ``source`` can be a fixture."""
        binding = source.names.get(name)
        if isinstance(binding, FUNCTIONS):
            given = _fixture_decorator(binding)
            if given is None:
                return None
            return ("fixture", (source, binding, given[1]))
        if isinstance(binding, tuple) and binding[0] == "value":
            value = binding[1]
            if isinstance(value, ast.Call):
                return ("unsure", None)
            if isinstance(value, ast.Name) and value.id != name:
                return self.fixture_of(source, value.id)
            if isinstance(value, ast.Attribute):
                owner = self.repository.expression(value.value, Scope(source, {}))
                if owner and owner[0] == "module":
                    inner = self.repository.modules[owner[1]]
                    return self.fixture_of(inner, value.attr)
            return None
        if isinstance(binding, tuple) and binding[0] == "from":
            origin = self.repository.absolute(binding[1], source)
            if origin not in self.repository.modules:
                return ("unsure", None)
            found = self.repository.member(origin, binding[2])
            if found[0] == "def" and isinstance(found[2], FUNCTIONS):
                given = _fixture_decorator(found[2])
                if given is not None:
                    return ("fixture", (found[1], found[2], given[1]))
            elif found[0] == "value":
                return self.fixture_of(found[1], binding[2])
        return None

    def provided(
        self, source: Source, seen: set[str] | None = None
    ) -> dict[str, list[Any]]:
        """Fixture name -> definitions this module brings into reach."""
        seen = seen if seen is not None else set()
        out: dict[str, list[Any]] = {}
        if source.name in seen:
            return out
        seen.add(source.name)
        for name in source.names:
            found = self.fixture_of(source, name)
            if found is None:
                continue
            key = name
            if found[0] == "fixture":
                given = _fixture_decorator(found[1][1])
                key = given[0] or name
            out.setdefault(key, []).append(found)
        for star in source.stars:
            origin = self.repository.modules.get(self.repository.absolute(star, source))
            if origin:
                for key, value in self.provided(origin, seen).items():
                    out.setdefault(key, []).extend(value)
        plugins = source.names.get("pytest_plugins")
        if plugins and plugins[0] == "value" and plugins[1] is not None:
            for text in ast.walk(plugins[1]):
                if isinstance(text, ast.Constant) and isinstance(text.value, str):
                    origin = self.repository.modules.get(text.value)
                    if origin:
                        for key, value in self.provided(origin, seen).items():
                            out.setdefault(key, []).extend(value)
        return out

    def conftests(self, source: Source) -> list[Source]:
        """The conftest modules over a test file, the nearest last."""
        assert source.path is not None
        root = self.repository.root
        by_path = {m.path: m for m in self.repository.modules.values() if m.path}
        folders = [source.path.parent, *source.path.parent.parents]
        found = []
        for folder in reversed(folders):
            if folder == root or root in folder.parents:
                conftest = by_path.get(folder / "conftest.py")
                if conftest and conftest is not source:
                    found.append(conftest)
        return found

    def fixtures(self, source: Source, plugins: set[str]) -> None:
        tests = list(_tests_of(source.tree))
        if not tests:
            return
        over = self.conftests(source)
        reach: dict[str, list[Any]] = {}
        for module in [*over, source]:
            reach.update(self.provided(module))
        hooks = any("pytest_generate_tests" in m.names for m in [*over, source])
        everything = [f for found in reach.values() for f in found]
        autouse = [
            data for kind, data in everything if kind == "fixture" and _autouse(data[1])
        ]
        done: set[tuple[int, str]] = set()
        for function, classes, marks in tests:
            local = dict(reach)
            for cls in classes:
                for node in cls.body:
                    given = (
                        _fixture_decorator(node)
                        if isinstance(node, FUNCTIONS)
                        else None
                    )
                    if given:
                        local[given[0] or node.name] = [
                            ("fixture", (source, node, True))
                        ]
            marks = self.marked(source, marks)
            direct, unsure = _parametrized(marks)
            if unsure:
                self.skip(
                    "parametrize names built at run time",
                    source,
                    function.lineno,
                    function.name,
                )
                continue
            wanted = [
                (name, function.name) for name in _requested(function, bool(classes))
            ]
            wanted += [(name, function.name) for name in _used(marks)]
            for _, node, method in autouse:
                wanted += [(name, node.name) for name in _requested(node, method)]
            stack = list(wanted)
            visited: set[str] = set()
            while stack:
                name, asker = stack.pop()
                if name in direct or name in visited:
                    continue
                visited.add(name)
                self.counts["fixture requests"] += 1
                if name in local:
                    for kind, data in local[name]:
                        if kind == "fixture":
                            _, node, method = data
                            stack += [
                                (n, node.name)
                                for n in _requested(node, method)
                                if n != name
                            ]
                        else:
                            self.skip(
                                "a fixture made by a call or from outside",
                                source,
                                function.lineno,
                                name,
                            )
                elif name in BUILTIN_FIXTURES or name in plugins:
                    continue
                elif hooks:
                    self.skip(
                        "may come from pytest_generate_tests",
                        source,
                        function.lineno,
                        name,
                    )
                elif (id(function), name) not in done:
                    done.add((id(function), name))
                    by = "" if asker == function.name else f" (through {asker})"
                    self.find(
                        "fixture",
                        source,
                        function.lineno,
                        name,
                        f"asked by {function.name}{by}, nothing in reach defines it",
                    )

    def marked(self, source: Source, marks: list[ast.expr]) -> list[ast.expr]:
        """A mark kept in a name stands for what was assigned to it."""
        out = []
        for mark in marks:
            if isinstance(mark, ast.Name | ast.Attribute):
                found = self.repository.expression(mark, Scope(source, {}))
                if found is None:
                    owner, name = source, getattr(mark, "id", None)
                    if isinstance(mark, ast.Attribute):
                        holder = self.repository.expression(
                            mark.value, Scope(source, {})
                        )
                        if holder and holder[0] == "module":
                            owner, name = self.repository.modules[holder[1]], mark.attr
                    if name in owner.names:
                        found = self.repository.member(owner.name, name)
                if found and found[0] == "value" and found[2] is not None:
                    mark = found[2]
            out.append(mark)
        return out

    def run(self) -> None:
        plugins = _plugin_fixtures()
        every = []
        for source in self.tests:
            self.counts["test files read"] += 1
            source.tree  # noqa: B018 - parsed here, so that `broken` is known
            if source.broken:
                self.find("import", source, 1, source.name, source.broken)
                continue
            self.imports(source)
            every.append((source, list(_scopes(self.repository, source))))
        for _, scopes in every:
            for node, scope, nodes, parents in scopes:
                self.patches(node, scope, nodes, parents)
        for source, scopes in every:
            wide = ("TypeError", "Exception")
            self.raising |= _meant_to_raise(source.tree, wide)
            # a model that forbids other words answers with ValidationError
            self.refusing |= _meant_to_raise(
                source.tree, ("ValidationError", "ValueError")
            )
            for node, scope, _, _ in scopes:
                if isinstance(node, FUNCTIONS):
                    self.homes[id(node)] = source.name
                    self.inner[id(node)] = scope
        for _, scopes in every:
            for _, scope, nodes, _ in scopes:
                self.product_calls(scope, nodes)
                for call in (n for n in nodes if isinstance(n, ast.Call)):
                    helper = self.helper(call.func, scope)
                    if helper:
                        self.handed_on(call, helper[1], scope)
        called: set[int] = set()
        for _, scopes in every:
            for _, scope, nodes, _ in scopes:
                self.calls(scope, nodes)
                for call in (n for n in nodes if isinstance(n, ast.Call)):
                    helper = self.helper(call.func, scope)
                    if helper:
                        called.add(id(helper[1]))
        self.unreached(called)
        for source, _ in every:
            leaf = source.path.name
            if leaf.startswith("test_") or leaf.endswith("_test.py"):
                self.fixtures(source, plugins)


def _fixture_decorator(node: Any) -> tuple[str | None, bool] | None:
    """(name= or None, False) when the function is a fixture."""
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        func = ast.unparse(call.func if call else decorator)
        if func.split(".")[-1] == "fixture":
            named = None
            for keyword in call.keywords if call else []:
                if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                    named = str(keyword.value.value)
            return named, False
    return None


def _keeps_signature(decorator: ast.expr) -> bool:
    call = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(call).split(".")[-1] == "classmethod" or _keeps_arguments(
        decorator
    )


def _class_target(name: str, cls: type) -> Target | str:
    if issubclass(cls, enum.Enum):
        return "an enum"
    if issubclass(cls, dict):
        return "a dict class"
    fields = getattr(cls, "model_fields", None)
    if isinstance(fields, dict):
        if getattr(cls, "model_config", {}).get("extra") != "forbid":
            return "a pydantic model that ignores other words"
        known = set(fields)
        known |= {f.alias for f in fields.values() if f.alias}
        return Target(name, closed=known)
    manager = getattr(cls, "_sa_class_manager", None)
    if manager is not None:
        from sqlalchemy.orm import decl_api

        if manager.original_init is decl_api._declarative_constructor:
            return Target(name, row=cls)
    if issubclass(cls, BaseException) and all(
        "__init__" not in vars(c) for c in cls.__mro__ if c.__module__ != "builtins"
    ):
        return "an exception with the built-in arguments"
    return Target(name, inspect.signature(cls))


def _merged(node: ast.expr) -> list[ast.expr]:
    """What ``**node`` spreads: the node, or what a dict written there merges."""
    if not isinstance(node, ast.Dict):
        return [node]
    return [v for k, v in zip(node.keys, node.values, strict=True) if k is None]


def _meant_to_raise(tree: ast.Module, names: tuple[str, ...]) -> set[int]:
    """The nodes a test expects one of these exceptions from."""
    out: set[int] = set()
    for node in ast.walk(tree):
        body: list[ast.stmt] = []
        if isinstance(node, ast.With | ast.AsyncWith):
            for item in node.items:
                text = ast.unparse(item.context_expr)
                if "raises(" in text and any(w in text for w in names):
                    body = node.body
        elif isinstance(node, ast.Try):
            caught = " ".join(
                ast.unparse(h.type) if h.type else "Exception" for h in node.handlers
            )
            if any(w in caught for w in names):
                body = node.body
        out.update(id(n) for statement in body for n in ast.walk(statement))
    return out


def _keeps_arguments(decorator: ast.expr) -> bool:
    """A decorator that leaves the function's arguments as written."""
    call = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(call).split(".")[-1] in (
        "contextmanager",
        "asynccontextmanager",
        "staticmethod",
        "cache",
        "lru_cache",
    )


def _autouse(node: Any) -> bool:
    return any(
        isinstance(d, ast.Call)
        and any(
            k.arg == "autouse" and ast.unparse(k.value) == "True" for k in d.keywords
        )
        for d in node.decorator_list
    )


def _requested(node: Any, method: bool) -> list[str]:
    args = node.args
    positional = [a.arg for a in (*args.posonlyargs, *args.args)]
    positional = positional[: len(positional) - len(args.defaults)]
    decorators = [ast.unparse(d) for d in node.decorator_list]
    if method and not any("staticmethod" in d for d in decorators):
        positional = positional[1:]
    # mock.patch decorators hand their mocks over first; given() fills from the end.
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        func = ast.unparse(decorator.func)
        keywords = {k.arg for k in decorator.keywords}
        if func.endswith("patch.object"):
            if len(decorator.args) < 3 and "new" not in keywords:
                positional = positional[1:]
        elif func.split(".")[-1] == "patch" and "monkeypatch" not in func:
            if len(decorator.args) < 2 and "new" not in keywords:
                positional = positional[1:]
        elif func.split(".")[-1] == "given":
            positional = positional[: max(0, len(positional) - len(decorator.args))]
    given: set[str] = set()
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and ast.unparse(decorator.func).endswith(
            "given"
        ):
            given.update(k.arg for k in decorator.keywords if k.arg)
    keyword_only = [
        a.arg
        for a, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if default is None
    ]
    return [n for n in [*positional, *keyword_only] if n not in given]


def _tests_of(
    tree: ast.Module,
) -> Iterator[tuple[Any, list[ast.ClassDef], list[ast.expr]]]:
    """(function, its classes, the marks over it) of every test."""
    module_marks: list[ast.expr] = []
    for name, binding in _bindings(tree.body):
        if name == "pytestmark" and binding[0] == "value" and binding[1] is not None:
            value = binding[1]
            many = isinstance(value, ast.List | ast.Tuple)
            module_marks += value.elts if many else [value]

    def walk(body: list[ast.stmt], classes: list, marks: list) -> Iterator:
        for node in body:
            if isinstance(node, FUNCTIONS) and node.name.startswith("test"):
                yield node, classes, [*marks, *node.decorator_list]
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                yield from walk(
                    node.body, [*classes, node], [*marks, *node.decorator_list]
                )
            elif isinstance(node, ast.If | ast.Try | ast.With):
                yield from walk(node.body, classes, marks)

    yield from walk(tree.body, [], module_marks)


def _parametrized(marks: list[ast.expr]) -> tuple[set[str], bool]:
    """The argument names parametrize gives itself; True: can't be read."""
    names: set[str] = set()
    for mark in marks:
        if not isinstance(mark, ast.Call):
            continue
        if not ast.unparse(mark.func).endswith("parametrize"):
            continue
        keywords = {k.arg: k.value for k in mark.keywords}
        first = mark.args[0] if mark.args else keywords.get("argnames")
        if isinstance(first, ast.Constant):
            given = [n.strip() for n in str(first.value).split(",") if n.strip()]
        elif isinstance(first, ast.List | ast.Tuple) and all(
            isinstance(e, ast.Constant) for e in first.elts
        ):
            given = [str(e.value) for e in first.elts]
        else:
            return names, True
        indirect = keywords.get("indirect")
        if indirect is None:
            names.update(given)
        elif isinstance(indirect, ast.Constant):
            if not indirect.value:
                names.update(given)
        elif isinstance(indirect, ast.List | ast.Tuple):
            asked = {e.value for e in indirect.elts if isinstance(e, ast.Constant)}
            names.update(n for n in given if n not in asked)
    return names, False


def _used(marks: list[ast.expr]) -> list[str]:
    return [
        str(a.value)
        for m in marks
        if isinstance(m, ast.Call) and ast.unparse(m.func).endswith("usefixtures")
        for a in m.args
        if isinstance(a, ast.Constant)
    ]


def _plugin_fixtures() -> set[str]:
    """Fixtures of the installed pytest plugins, read from their source."""
    found: set[str] = set()
    for entry in metadata.entry_points(group="pytest11"):
        spec = importlib.util.find_spec(entry.module.split(".")[0])
        if spec is None or spec.origin is None:
            continue
        origin = Path(spec.origin)
        paths = (
            origin.parent.rglob("*.py") if origin.name == "__init__.py" else [origin]
        )
        for path in paths:
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if isinstance(node, FUNCTIONS):
                    given = _fixture_decorator(node)
                    if given:
                        found.add(given[0] or node.name)
    return found


def check(root: Path) -> Check:
    unbuilt = _Unbuilt()
    sys.meta_path.append(unbuilt)
    for folder in [root, *sorted(root.glob("packages/*/src"))]:
        sys.path.insert(0, str(folder))
    # What composing needs to exist; nothing listens at these addresses.
    os.environ.setdefault("TRUSTED_PROXY_NETWORKS", "192.0.2.1/32")
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@127.0.0.1:1/x")
    logging.disable(logging.CRITICAL)
    found = Check(Repository(root))
    found.run()
    found.counts["compiled parts not built here, stood in for"] = len(unbuilt.used)
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    named = "--unjudged" in arguments
    arguments = [a for a in arguments if a != "--unjudged"]
    result = check(Path(arguments[0]).resolve() if arguments else ROOT)
    for finding in sorted(result.findings, key=lambda f: (f.path, f.line, f.name)):
        print(finding)
    for name, count in sorted(result.counts.items()):
        print(f"{name}: {count}")
    reasons = Counter(reason for reason, _ in result.unjudged)
    print(f"not judged: {len(result.unjudged)}")
    for reason, count in reasons.most_common():
        print(f"  {count} {reason}")
    if named:
        for reason, where in sorted(result.unjudged):
            print(f"  {where} -- {reason}")
        for module, why in sorted(result.repository.import_failures.items()):
            print(f"  does not import here: {module}: {why}")
    kinds = Counter(f.kind for f in result.findings)
    print(
        "tests stand on what isn't there: "
        f"{len(result.findings)} {dict(sorted(kinds.items()))}"
    )
    return 1 if result.findings else 0


if __name__ == "__main__":  # pragma: no cover
    try:
        code = main()
    except Exception:
        logging.disable(logging.NOTSET)
        import traceback

        traceback.print_exc()
        code = 2
    sys.stdout.flush()
    # Importing the product may leave a thread running; don't wait for it.
    os._exit(code)
