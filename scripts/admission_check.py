#!/usr/bin/env python3
"""Admission check: does what changed since a base load and register.

    cd <worktree> && "$PYTHON" <this script> <base> [--all] [--kit <folder>]

``$PYTHON`` is an interpreter with Starter's dependencies. The check imports
modules and builds registries. No database, request or test is run, nothing is
written into the worktree, nothing is repaired and there is no list of
exceptions. A head that has not passed it is "written, awaiting admission".

A fault fails (exit 1). What the base has just the same is listed as standing
and does not fail (``--all`` counts it); an app that does not load, a broken
chain of database steps, a step naming a schema nobody has, a file that does not
parse and a conflict mark fail wherever they come from. The base is read only
when something was found. What
could not be checked is said under "not checked".

``--kit`` (or ADMISSION_KIT) is the keepers' start-check folder
(``app_commands.py``, ``imports.py``): with it the three apps are composed and
every declared command built. Exit 2: the check could not run, or did not
finish what it set out to do; the head is not judged.

The module edge and import rules run against the base (the package alone,
tests/composition_case.py, stays the keepers'). A module that does not import
by itself is a fault. Each touched package and
every package that needs one loads in its own process and sets up its tables.
What loaded on a stand-in for a compiled part is named as not checked.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import importlib.abc
import importlib.util
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import traceback
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

HERE = Path(__file__).resolve().parent
#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
#: Where the keepers' kit usually stands, from the folders above a worktree.
KIT = "reviews/adoption-2026-12-14/tools/starter-compose"
SLOW = 300
#: Third-party parts nearly every import needs: loaded once, before the forks.
OUTSIDE = (
    "sqlalchemy.orm",
    "sqlalchemy.dialects.postgresql",
    "alembic.context",
    "fastapi",
    "pydantic",
    "jinja2",
)
#: Also loaded once, only where the change leaves the kernel alone.
KERNEL = ("app_factory", "doctype_resource", "lists", "records", "modules")


# -- in a forked process, with the tree on the path ----------------------------


class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """A stand-in for a compiled part that is not built here (as the keepers'
    compose.py does), and a note of which were used."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name.startswith("dotmac_") and name.endswith("._native"):
            folder = name.split(".")[0]
            built = any(
                next(Path(entry, folder).glob("_native*.so"), None)
                for entry in sys.path
                if entry
            )
            if not built:
                return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        from unittest.mock import MagicMock

        self.used.add(spec.name)
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module: Any) -> None:
        pass


def _prepare() -> _Native:
    import logging

    logging.disable(logging.CRITICAL)
    native = _Native()
    sys.meta_path.insert(0, native)
    return native


def _kernel_is_this_tree(root: Path) -> None:
    import dotmac_kernel

    if not Path(dotmac_kernel.__file__).resolve().is_relative_to(root):
        raise RuntimeError(f"the kernel imported is not this tree's: {dotmac_kernel}")
    # No database here, so no module choice to lose (kernels that have one).
    try:
        from dotmac_kernel.module_choice import assume_released_when_unread
    except ImportError:
        return
    assume_released_when_unread()


def _place(root: Path, error: BaseException) -> tuple[str, int] | None:
    """The last line of this tree the error passed through."""
    if isinstance(error, SyntaxError) and error.filename:
        found = Path(error.filename)
        if found.is_relative_to(root):
            return found.relative_to(root).as_posix(), error.lineno or 1
    for frame in reversed(traceback.extract_tb(error.__traceback__)):
        found = Path(frame.filename)
        if found.is_relative_to(root) and found != Path(__file__).resolve():
            return found.relative_to(root).as_posix(), frame.lineno or 1
    return None


def _said(error: BaseException) -> str:
    return f"{type(error).__name__}: {' '.join(str(error).split())[:300]}"


def _ours(root: Path, name: str) -> bool:
    top = name.split(".")[0]
    return top.startswith("dotmac_") or (root / top).is_dir()


def _packages(root: Path) -> dict[str, str]:
    """Folder under packages/ to the name it is imported by."""
    found = {}
    for source in sorted(root.glob("packages/*/src")):
        names = [p.name for p in source.iterdir() if (p / "__init__.py").is_file()]
        if names:
            found[source.parent.name] = sorted(names)[0]
    return found


def _wanted(root: Path, folder: str) -> list[str]:
    """The packages of this tree a package's own pyproject says it needs."""
    path = root / "packages" / folder / "pyproject.toml"
    if not path.is_file():
        return []
    said = tomllib.loads(path.read_text(encoding="utf-8"))
    names = [
        *said.get("tool", {}).get("poetry", {}).get("dependencies", {}),
        *(
            re.split(r"[ <>=~!\[;(]", line, maxsplit=1)[0]
            for line in said.get("project", {}).get("dependencies", [])
        ),
    ]
    return [n for n in names if (root / "packages" / n).is_dir()]


def _order(root: Path, folders: list[str]) -> list[str]:
    """``folders`` with everything they need, what is needed first."""
    done: list[str] = []
    seen: set[str] = set()

    def visit(folder: str) -> None:
        if folder in seen:
            return
        seen.add(folder)
        for need in _wanted(root, folder):
            visit(need)
        done.append(folder)

    for folder in folders:
        visit(folder)
    return done


def _load_manifests(
    root: Path, folders: list[str]
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """(code to manifest, code to its file, folders whose manifest failed)."""
    names = _packages(root)
    found: dict[str, Any] = {}
    files: dict[str, str] = {}
    unread: list[str] = []
    for folder in folders:
        if folder not in names:
            continue
        path = root / "packages" / folder / "src" / names[folder] / "manifest.py"
        if not path.is_file():
            continue
        try:
            manifest = importlib.import_module(f"{names[folder]}.manifest").module
        except BaseException:  # said by the import step, where changed
            unread.append(folder)
            continue
        found[manifest.name] = manifest
        files[manifest.name] = path.relative_to(root).as_posix()
    return found, files, unread


def _child_import(root: Path, native: _Native, module: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    try:
        loaded = importlib.import_module(module)
        # The package's public names, also the ones loaded only when asked for.
        for name in getattr(loaded, "__all__", ()):
            if not hasattr(loaded, name):
                raise AttributeError(f"__all__ names {name!r}, which is not there")
    except ModuleNotFoundError as error:
        if error.name and not _ours(root, error.name):
            result["missing"] = error.name
        else:
            result["fault"] = [_place(root, error), _said(error)]
    except BaseException as error:  # a module may raise anything at import
        result["fault"] = [_place(root, error), _said(error)]
    result["stand_ins"] = sorted(native.used)
    return result


def _child_import_after(
    root: Path, native: _Native, module: str, folder: str
) -> dict[str, Any]:
    """Again, after what the package needs: a link to another module's record
    can only be made once that module has declared it."""
    _load_manifests(root, [f for f in _order(root, [folder]) if f != folder])
    return _child_import(root, native, module)


def _child_alone(root: Path, native: _Native, folder: str) -> dict[str, Any]:
    """One package by itself: it imports, and its tables set up."""
    name = _packages(root)[folder]
    source = root / "packages" / folder / "src" / name
    result: dict[str, Any] = {}
    try:
        importlib.import_module(name)
        for part in ("manifest", "models"):
            if (source / f"{part}.py").is_file() or (source / part).is_dir():
                importlib.import_module(f"{name}.{part}")
        from dotmac_kernel.models import Base
        from sqlalchemy.orm import configure_mappers

        configure_mappers()
        # Every key that leads nowhere, in one order: a package's keys are a
        # set, so "the first that fails" names another one each run and the
        # base's copy of an old fault isn't recognised (D-1381).
        broken = []
        for table in list(Base.metadata.tables.values()):
            for key in table.foreign_keys:
                try:
                    key.column  # noqa: B018 - raises where the other table isn't there
                except Exception as error:
                    broken.append(
                        f"{type(error).__name__}: {table.fullname}.{key.parent.name}"
                        f" -> {key.target_fullname}"
                    )
        if broken:
            result["broken"] = sorted(broken)
    except ModuleNotFoundError as error:
        if error.name and not _ours(root, error.name):
            result["missing"] = error.name
        else:
            result["fault"] = [_place(root, error), _said(error)]
    except BaseException as error:  # a module may raise anything at import
        result["fault"] = [_place(root, error), _said(error)]
    result["stand_ins"] = sorted(native.used)
    return result


def _with_dependents(root: Path, folders: list[str]) -> list[str]:
    """``folders`` and every package that needs one of them, through others too."""
    every = list(_packages(root))
    if "dotmac-kernel" in folders:
        return sorted(every)
    found = set(folders) & set(every)
    while more := {
        f for f in every if f not in found and found.intersection(_wanted(root, f))
    }:
        found |= more
    return sorted(found)


def _registries(
    manifests: list[Any], stops: list[str]
) -> list[tuple[str, BaseException]]:
    """Build what a start builds from declarations, with the kernel's own code.
    Each registry is tried by itself and lists all its faults (every_fault.py),
    so one fault doesn't hide the next."""
    from dotmac_kernel import app_factory as factory

    failed: list[tuple[str, BaseException]] = []
    made: dict[str, Any] = {}

    def build(name: str, function: Any) -> None:
        try:
            made[name] = function()
        except BaseException as error:
            failed.append((name, error))
            more, built, stopped = _script(HERE / "every_fault.py").again(
                function, error
            )
            failed.extend((name, further) for further in more)
            if built is not None:  # so what stands on it is judged too
                made[name] = built
            if stopped is not None:
                said = f"its listing stopped at: {_said(stopped)}"
                stops.append(f"registry {name}: {said}")

    def has(name: str) -> Any:
        return getattr(factory, name, None)

    build("modules", lambda: factory.ModuleRegistry(manifests))

    def install(name: str, *given: Any) -> None:
        """As a start installs it, so that what follows is judged against it."""
        if has(name) and all(value is not None for value in given):
            build(name.replace("_", " "), lambda: has(name)(*given))

    if "modules" in made:
        manifests = list(made["modules"].startup_order())
        # what the modules give each other; a start installs it before the rest
        install("install_contributions", made["modules"].contributions)
    if has("check_kinds"):
        build("record kinds", lambda: factory.check_kinds(manifests))
    if has("with_switch_page"):
        build("switch page", lambda: factory.with_switch_page(manifests, manifests))
        manifests = made.get("switch page", manifests)

    def rights() -> Any:
        of_modules = {p.code for m in manifests for p in m.permissions}
        kernel = tuple(
            p for p in factory.kind_permissions() if p.code not in of_modules
        )
        return factory.PermissionCatalogue.from_manifests(manifests, kernel=kernel)

    build("rights", rights)
    install("install_permissions", made.get("rights"))
    for name, title in (
        ("AuditActionRegistry", "audit actions"),
        ("OutboxEventTypeRegistry", "event types"),
        ("CapabilityCatalogue", "capabilities"),
        ("FlagCatalogue", "flags"),
        ("SettingDomainRegistry", "setting domains"),
        ("SettingValueTypeRegistry", "setting value types"),
        ("ScopeKindRegistry", "scope kinds"),
        ("StatusVocabularyRegistry", "status words"),
    ):
        if has(name):
            build(title, lambda n=name: has(n).from_manifests(manifests))
    install("install_flags", made.get("flags"))
    install("install_setting_domains", made.get("setting domains"))
    install("install_setting_value_types", made.get("setting value types"))
    install("install_scope_kinds", made.get("scope kinds"))
    if has("check_never_out"):
        build("never out", lambda: factory.check_never_out(manifests))
    if has("check_link_purposes"):
        build("link purposes", lambda: factory.check_link_purposes(manifests))

    levels = factory.DEFAULT_FIGURE_LEVELS

    def words() -> Any:
        placeable = factory.gathered(manifests)
        return factory.WordingRegistry.from_manifests(
            manifests,
            extra_columns={
                code: tuple(
                    factory.ColumnSpec(key, part.label, default=False)
                    for key, part in parts.items()
                )
                for code, parts in placeable.items()
            },
            assembly_words=[
                *(lv.label for lv in levels),
                *factory.FIELD_ERROR_WORDS.values(),
                *factory.ACTION_WORDS.values(),
            ],
        )

    build("words", words)
    if "words" not in made or "rights" not in made:
        return failed
    catalogues = made["words"].catalogue_map()
    install("register_wording_specs", made["words"])
    if "flags" in made:
        specs = factory.all_specs
        build(
            "settings pages",
            lambda: factory.validate_settings_pages(
                manifests,
                groups=None,
                permissions=made["rights"],
                flags=made["flags"],
                secret_settings={
                    (str(s.domain), s.key) for s in specs() if s.is_secret
                },
                registered_settings={(str(s.domain), s.key) for s in specs()}
                - (
                    getattr(factory, "settings_of_uncomposed", lambda _: set())(
                        manifests
                    )
                ),
                owned_settings={
                    (str(s.domain), s.key) for s in specs() if s.owned_by is not None
                },
                owned_settings_incomplete={
                    f"{s.domain}/{s.key}"
                    for s in specs()
                    if bool(s.owned_by) != bool(s.change_in)
                },
                wording=made["words"],
            ),
        )
    build(
        "lists",
        lambda: factory.validate_lists(
            manifests,
            permissions=made["rights"],
            catalogues=catalogues,
            levels=levels,
        ),
    )
    if "lists" in made:
        build(
            "records",
            lambda: factory.validate_records(
                manifests,
                lists=made["lists"],
                permissions=made["rights"],
                catalogues=catalogues,
                enabled={m.name for m in manifests},
            ),
        )
    return failed


def _declared_at(root: Path, file: str, text: str) -> tuple[str, int]:
    """The line of a package that holds a name the error quotes, else the first
    line of its manifest."""
    folder = (root / file).parent
    for quoted in re.findall(r"'([a-z0-9_.\-]{3,})'", text):
        for path in sorted(folder.rglob("*.py")):
            lines = path.read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines, 1):
                if f'"{quoted}"' in line:
                    return path.relative_to(root).as_posix(), number
    return file, 1


def _child_registries(root: Path, changed: list[str]) -> dict[str, Any]:
    """Every package, composed the way the apps do it: the example app's own
    modules (its variants and the ones it wires itself), and the package's
    default module for what it doesn't compose. A package built by itself is
    no app, and its registries refuse what every app accepts."""
    names = _packages(root)
    manifests, files, unread = _load_manifests(root, _order(root, list(names)))
    try:
        from app.example.assembly import assembly
    except BaseException as error:
        said = "registries not built: the example app's assembly does not load: "
        where = _place(root, error) or ("app/example/assembly.py", 1)
        faults = [[list(where), said + _said(error), ""]]
        return {"faults": faults, "skipped": [], "built": False}
    manifests |= {m.name: m for m in assembly.modules}
    skipped: list[str] = []
    composed = {f"dotmac-{name.replace('_', '-')}" for name in manifests}
    if unread := sorted(set(unread) - composed):
        skipped.append(
            f"registries without {len(unread)} manifest(s) that did not import: "
            f"{', '.join(unread)}"
        )
    own = [f for f in files.values() if f.split("/")[1] in changed]
    faults = []
    for name, error in _registries([manifests[c] for c in sorted(manifests)], skipped):
        text = _said(error)
        where = _place(root, error)
        if where is None or where[0].startswith("packages/dotmac-kernel/"):
            found = (_declared_at(root, file, text) for file in own)
            where = next((at for at in found if at[1] != 1), ("(all packages)", 1))
        faults.append([list(where), f"registry {name}: {text}", ""])
    return {"faults": faults, "skipped": skipped, "built": True}


def _child_ledger() -> dict[str, Any]:
    from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER

    return {"owners": [[o.db_schema, o.branch_label] for o in MIGRATION_OWNER_LEDGER]}


def serve(root: Path, tasks_file: str) -> int:
    """Load what every task needs once, then fork one process per task."""
    said = json.loads(Path(tasks_file).read_text(encoding="utf-8"))
    native = _prepare()
    _kernel_is_this_tree(root)
    for name in OUTSIDE:
        importlib.import_module(name)
    if said["kernel"]:
        for name in KERNEL:
            try:
                importlib.import_module(f"dotmac_kernel.{name}")
            except BaseException:  # each task then says it for itself
                break
    held = Path(tasks_file).parent
    running: set[int] = set()
    for number, task in enumerate(said["tasks"]):
        while len(running) >= said["jobs"]:
            running.discard(os.wait()[0])
        sys.stdout.flush()
        pid = os.fork()
        if pid:
            running.add(pid)
            continue
        try:
            signal.alarm(SLOW)
            mode, args = task[0], task[1:]
            if mode == "import":
                result = _child_import(root, native, *args)
            elif mode == "import_after":
                result = _child_import_after(root, native, *args)
            elif mode == "alone":
                result = _child_alone(root, native, *args)
            elif mode == "registries":
                result = _child_registries(root, *args)
                result["stand_ins"] = sorted(native.used)
            else:
                result = _child_ledger()
        except BaseException as error:
            result = {"broke": _said(error)}
        (held / f"{number}.json").write_text(json.dumps(result), encoding="utf-8")
        os._exit(0)  # threads a module started don't keep it open
    while running:
        running.discard(os.wait()[0])
    return 0


# -- the parent ----------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    file: str
    line: int
    text: str
    #: what makes it the same finding in the base (no line numbers)
    key: str
    #: fails also where the base has it
    always: bool = False


class Report:
    def __init__(self) -> None:
        self.checked: list[str] = []
        self.unchecked: list[str] = []
        #: set out to do and not finished: the head is then not judged
        self.unfinished: list[str] = []
        self.found: dict[str, Found] = {}
        #: what failed to load, so the base is asked for these and no others
        self.modules: set[str] = set()
        self.scopes: set[str] = set()
        self.alone: set[str] = set()

    def fault(
        self, file: str, line: int, text: str, key: str = "", always: bool = False
    ) -> None:
        key = key or f"{file} {text}"
        self.found.setdefault(key, Found(file, line, text, key, always))


class Tree:
    """A tree to load from: the worktree, or the base unpacked beside it."""

    def __init__(self, root: Path, held: Path, jobs: int, kernel: bool) -> None:
        self.root = root
        self.held = held
        self.jobs = jobs
        self.kernel = kernel
        python_path = [root, *sorted(root.glob("packages/*/src"))]
        self.env = {
            "GIT_NO_LAZY_FETCH": "1",  # the rules call git (D-1369)
            "HOME": os.environ.get("HOME", ""),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": os.pathsep.join(str(p) for p in python_path),
            # compiled once for this run, outside the worktree, removed after
            "PYTHONPYCACHEPREFIX": str(held / "compiled"),
            "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
            "DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:1/x",
        }

    def run(self, command: list[str], **extra: str) -> tuple[int, str]:
        try:
            done = subprocess.run(
                [sys.executable, *command],
                cwd=self.root,
                env={**self.env, **extra},
                capture_output=True,
                text=True,
                timeout=SLOW * 2,
            )
        except subprocess.TimeoutExpired:
            return -1, f"not finished after {SLOW * 2} seconds"
        return done.returncode, done.stdout + done.stderr

    def tasks(self, tasks: list[list[str]]) -> list[dict[str, Any]]:
        """One forked process per task; a task that left no answer says why."""
        if not tasks:
            return []
        held = Path(tempfile.mkdtemp(dir=self.held))
        said = {"tasks": tasks, "jobs": self.jobs, "kernel": self.kernel}
        (held / "tasks.json").write_text(json.dumps(said), encoding="utf-8")
        _, out = self.run(
            [
                "-P",
                str(Path(__file__).resolve()),
                "--serve",
                str(self.root),
                str(held / "tasks.json"),
            ]
        )
        why = " | ".join(out.strip().splitlines()[-3:])[:300] or "no answer"
        results = []
        for number in range(len(tasks)):
            path = held / f"{number}.json"
            results.append(
                json.loads(path.read_text(encoding="utf-8"))
                if path.is_file()
                else {"broke": why}
            )
        return results


class Change:
    def __init__(self, root: Path, base: str) -> None:
        self.root = root
        self.unpacking = threading.Lock()
        self.base = self.git("merge-base", base, "HEAD").strip()
        listed = self.git("diff", "--name-status", "--no-renames", "-z", self.base)
        parts = listed.split("\0")
        pairs = list(zip(parts[::2], parts[1::2], strict=False))
        self.deleted = {name for status, name in pairs if status == "D"}
        changed = {name for status, name in pairs if status != "D"}
        new = self.git("ls-files", "--others", "--exclude-standard", "-z")
        self.changed = sorted(changed | {n for n in new.split("\0") if n})

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        )
        if done.returncode:  # could not run (exit 2), not a verdict on the head
            raise RuntimeError(f"git {args[0]}: {done.stderr.strip()}")
        return done.stdout

    def unpack_base(self, into: Path) -> None:
        archive = into.parent / "base.tar"
        self.git("archive", "-o", str(archive), self.base)
        with tarfile.open(archive) as held:
            held.extractall(into, filter="data")
        archive.unlink()

    def base_tree(self, held: Path) -> Path:
        """The base unpacked once in a run, for whoever asks first."""
        with self.unpacking:
            root = held / "base" / "tree"
            if not root.is_dir():
                (held / "base").mkdir(exist_ok=True)
                self.unpack_base(root)
            return root


def modules_to_import(change: Change) -> dict[str, tuple[str, str]]:
    """Module name to (the changed file that asks for it, its package folder)."""
    wanted: dict[str, tuple[str, str]] = {}
    for name in change.changed:
        parts = Path(name).parts
        if not name.endswith(".py") or "migrations" in parts or "tests" in parts:
            continue
        folder = ""
        if parts[0] == "packages" and len(parts) > 3 and parts[2] == "src":
            folder = parts[1]
            dotted = list(Path(*parts[3:]).with_suffix("").parts)
            package = dotted[0]
            wanted.setdefault(package, (name, folder))  # its public exports
            source = change.root / "packages" / folder / "src" / package
            if (source / "manifest.py").is_file():
                wanted.setdefault(f"{package}.manifest", (name, folder))
        elif parts[0].startswith(("app", "example")):
            dotted = list(Path(name).with_suffix("").parts)
        else:
            continue
        if dotted[-1] in ("__init__", "__main__"):
            dotted.pop()
        if dotted:
            wanted[".".join(dotted)] = (name, folder)
    return wanted


def changed_packages(change: Change) -> list[str]:
    touched = {
        Path(name).parts[1]
        for name in [*change.changed, *change.deleted]
        if name.startswith("packages/") and "/src/" in name and name.endswith(".py")
    }
    return sorted(touched & set(_packages(change.root)))


def _same(root: Path, text: str) -> str:
    """The text without where the tree stands."""
    return text.replace(f"{root}/", "").replace(str(root), "")


def _steady(text: str) -> str:
    """A missing table without the column it was met through: which of a table's
    keys fails first changes from run to run (D-1381)."""
    text = re.sub(r"(associated with column '\w+)\.\w+'", r"\1'", text)
    return re.sub(r" to target column '\w+'", "", text)


def check_loading(
    tree: Tree,
    report: Report,
    wanted: dict[str, tuple[str, str]],
    scopes: list[str],
    alone: list[str],
) -> None:
    """Imports, packages by themselves and registries. The same call reads the
    head and the base."""
    modules = list(wanted)
    scopes = [s for s in scopes if not s or s in _packages(tree.root)]
    alone = [f for f in alone if f in _packages(tree.root)]
    tasks = [["import", m] for m in modules]
    tasks += [["alone", folder] for folder in alone]
    if scopes:  # one build, as the apps compose; it covers every changed package
        tasks.append(["registries", [folder for folder in scopes if folder]])
    results = tree.tasks(tasks)
    imported = dict(zip(modules, results[: len(modules)], strict=True))
    packaged = results[len(modules) : len(modules) + len(alone)]
    again = [m for m, r in imported.items() if "fault" in r and wanted[m][1]]
    after = tree.tasks([["import_after", m, wanted[m][1]] for m in again])
    later: set[str] = set()
    for module, result in zip(again, after, strict=True):
        if "broke" in result:
            report.unfinished.append(f"import of {module}: {result['broke']}")
        elif "fault" not in result and "missing" not in result:
            later.add(module)

    missing: dict[str, list[str]] = {}
    stood_in: set[str] = set()

    def judged(what: str, result: dict[str, Any]) -> bool:
        """It finished, what it needs is installed: its result counts."""
        if "broke" in result:
            report.unfinished.append(f"{what}: {result['broke']}")
            return False
        stood_in.update(n.split(".")[0] for n in result["stand_ins"])
        if "missing" in result:
            missing.setdefault(result["missing"], []).append(what)
            return False
        return True

    done = 0
    for module, result in imported.items():
        if not judged(f"import of {module}", result):
            continue
        done += not result["stand_ins"]
        if "fault" in result:
            where, text = result["fault"]
            file, line = where or (wanted[module][0], 1)
            report.modules.add(module)
            said = f"does not import: {_same(tree.root, text)}"
            key = _steady(f"{file} {said}")
            if module in later:
                said += " (it loads once what its package names is loaded)"
            report.fault(file, line, said, key=key)

    loaded = 0
    for folder, result in zip(alone, packaged, strict=True):
        if not judged(f"{folder} by itself", result):
            continue
        broken = result.get("broken", [])
        loaded += not result["stand_ins"] and "fault" not in result and not broken
        if "fault" in result or broken:
            where, text = result.get("fault") or [None, ""]
            name = _packages(tree.root)[folder]
            source = f"packages/{folder}/src/{name}"
            last = "models.py" if (tree.root / source / "models.py").is_file() else ""
            file, line = where or (f"{source}/{last or '__init__.py'}", 1)
            report.alone.add(folder)
            for why in broken or [_same(tree.root, text)]:
                said = f"{folder} does not load by itself: {why}"
                key = _steady(f"{folder} by itself {why}")
                report.fault(file, line, said, key=key)

    for result in results[len(modules) + len(alone) :]:
        if "broke" in result:
            report.unfinished.append(f"registries: {result['broke']}")
            continue
        report.unchecked.extend(result["skipped"])
        stood_in.update(n.split(".")[0] for n in result["stand_ins"])
        for where, text, scope in result["faults"]:
            report.scopes.add(scope)
            text = _same(tree.root, text)
            report.fault(where[0], where[1], text, key=text)
        if result["built"]:
            report.checked.append(
                "registries: every package, composed as the example app does, "
                "each fault listed"
            )

    for name, asked in sorted(missing.items()):
        report.unchecked.append(
            f"{len(asked)} not loaded, {name} is not installed: " + ", ".join(asked[:8])
        )
    for name in sorted(stood_in):
        report.unchecked.append(
            f"{name.replace('_', '-')}, loaded on a stand-in for its compiled part"
        )
    if modules:
        report.checked.append(f"imports: {done} modules, each in a fresh process")
    if alone:
        report.checked.append(
            f"packages by themselves: {loaded} of {len(alone)} touched or needing "
            "a touched one load and set up their tables"
        )


def check_apps(tree: Tree, report: Report, kit: Path) -> None:
    """The three apps composed and their commands built, by the keepers' kit."""
    held = Path(tempfile.mkdtemp(dir=tree.held))
    apps = [
        a
        for a in _composed("main", tree.root)
        if (tree.root / (a.replace(".", "/") + ".py")).is_file()
    ]
    with ThreadPoolExecutor(len(apps) + 1) as pool:
        running = {
            app: pool.submit(
                tree.run,
                [str(kit / "app_commands.py"), app, str(tree.root)],
                COMMANDS_OUT=str(held / app),
                TB="-40",
            )
            for app in apps
        }
        inside = pool.submit(
            tree.run, ["-I", "-B", str(kit / "imports.py"), str(tree.root)]
        )
    frame = re.compile(r'File "([^"]+)", line (\d+)')
    for app, future in running.items():
        code, out = future.result()
        if code == -1:
            report.unfinished.append(f"{app}: {out}")
            continue
        lines = [x for x in out.splitlines() if not x.startswith('{"timestamp"')]
        start = app.replace(".", "/") + ".py"
        file, line = start, 1
        for found, number in frame.findall(out):
            path = Path(found)
            if path.is_relative_to(tree.root):
                file, line = path.relative_to(tree.root).as_posix(), int(number)
        loaded = any(x.startswith("composed ") for x in lines)
        commands = held / app
        built = commands.read_text().splitlines() if commands.is_file() else []
        if not loaded:
            said = [
                x for x in lines if re.match(r"[\w.]*(Error|Exception|Refused)\b", x)
            ]
            text = _same(tree.root, (said or lines or ["no output"])[-1][:300])
            report.fault(file, line, f"{app} does not load: {text}", always=True)
        for said in lines:
            if loaded and said.startswith(("rights never looked up:", "rights pack:")):
                report.fault(start, 1, f"{app}: {said}")
        for said in built:
            if said.startswith("does not build:"):
                report.fault(start, 1, f"{app}: {_same(tree.root, said)}")
            elif said.startswith("not built here:"):
                report.unchecked.append(f"{app}: {said}")
        if loaded and not any(x.startswith("built: ") for x in built):
            report.unfinished.append(f"{app}: commands not all built")
    report.checked.append(f"apps composed and commands built: {', '.join(apps)}")
    _, out = inside.result()
    for said in out.splitlines():
        found = re.match(r"import not there: (\S+?):(\d+) (.*)", said)
        if found:
            report.fault(found[1], int(found[2]), f"import not there: {found[3]}")
    if "imports loading does not run:" in out:
        report.checked.append("imports inside functions and steps (by reading)")
    else:
        report.unfinished.append("imports inside functions: the reader did not finish")


#: The joins' own rules between modules; each compares with the base itself.
RULES = (
    ("module edges", "scripts/module_edges.py", r"(rule\d+|kernel|code)\b.*"),
    ("import rule", "scripts/import_rule.py", r"\S+\.py:\d+: .*|circle: .*"),
)
#: What else they read, besides the two scripts, the packages' sources and
#: every pyproject.toml.
RULE_FILES = (
    ".github/release-modules.json",
    "tests/architecture/test_released_migrations.py",
)


def rules_read(names: Sequence[str]) -> bool:
    """Whether anything the two rules read has changed."""
    fixed = {script for _, script, _ in RULES} | set(RULE_FILES)
    return any(
        name in fixed
        or Path(name).name == "pyproject.toml"
        or re.match(r"packages/[^/]+/src/", name)
        for name in names
    )


def _answer(out: str) -> dict[str, Any] | None:
    """The line ``--pieces`` prints, with what stood in for a compiled part."""
    for line in reversed(out.splitlines()):
        if line.startswith('{"stands":'):
            said = json.loads(line)
            also = re.findall(r"^stood in: (\S+)", out, re.M)
            said["stood_in"] = sorted({*said["stood_in"], *also})
            return said
    return None


def check_rules(
    tree: Tree, report: Report, change: Change, held: Path, kit: Path | None
) -> None:
    """New findings only. The base is judged by the head's rules in a process
    with the base's own packages, once for each base, and the answer is kept."""
    if not rules_read([*change.changed, *change.deleted]):
        report.unchecked.append(
            "module edges and import rule: nothing they read has changed"
        )
        return
    path = _cache(change, kit)
    kept: dict[str, Any] = {}
    if path.is_file():
        kept = json.loads(path.read_text(encoding="utf-8")).get("rules", {})
    me = str(Path(__file__).resolve())

    def rule(said_as: tuple[str, str, str]) -> None:
        name, script, line = said_as
        if not (tree.root / script).is_file():
            report.unchecked.append(f"{name}: the branch has no checker")
            return
        command = ["-P", "-B", me, "--run", str(tree.root / script)]
        before = kept.get(name)
        if before is None:
            base = Tree(change.base_tree(held), held, tree.jobs, tree.kernel)
            code, out = base.run([*command, "--pieces", str(base.root)])
            before = None if code else _answer(out)
            if before is None:
                why = out.strip()[-200:]
                report.unfinished.append(f"{name}: the base is not judged: {why}")
                return
            kept[name] = before
        answer = held / f"before-{Path(script).stem}.json"
        answer.write_text(json.dumps(before), "utf-8")
        code, out = tree.run([*command, "--before", str(answer)])
        found = [x for x in out.splitlines() if re.fullmatch(line, x)]
        if code not in (0, 1) or (code == 1 and not found):
            report.unfinished.append(f"{name}: {out.strip()[-200:]}")
            return
        for said in found if code else []:
            place = re.match(r"(\S+\.py):(\d+): ", said)
            file, number = (place[1], int(place[2])) if place else (script, 1)
            report.fault(file, number, f"{name}: {said}", always=True)
        stood = set(re.findall(r"^stood in: (\S+)", out, re.M))
        if stood := sorted(stood | set(before["stood_in"])):
            report.unchecked.append(
                f"{name}, judged on stand-ins for the compiled parts of "
                f"{', '.join(n.split('.')[0] for n in stood)}"
            )
        else:
            report.checked.append(f"{name}, against the base")

    with ThreadPoolExecutor(len(RULES)) as pool:
        list(pool.map(rule, RULES))
    if kept:
        known: dict[str, Any] = {"asked": [], "found": []}
        if path.is_file():
            known = json.loads(path.read_text(encoding="utf-8"))
        _keep(path, {**known, "rules": kept})


def _script(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


def check_source(tree: Tree, report: Report, changed: list[str]) -> None:
    """What reading alone finds. Conflict marks and syntax in the changed files;
    the rest in the whole tree, where the base then says what is standing."""
    present = [n for n in changed if (tree.root / n).is_file()]
    for name in present:
        try:
            source = (tree.root / name).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(source.splitlines(), 1):
            if line.startswith(("<<<<<<< ", ">>>>>>> ", "||||||| ")):
                report.fault(
                    name, number, "conflict mark left in the file", always=True
                )
        if name.endswith(".py"):
            try:
                ast.parse(source, filename=name)
            except SyntaxError as error:
                report.fault(
                    name,
                    error.lineno or 1,
                    f"does not parse: {error.msg}",
                    always=True,
                )
    report.checked.append(f"conflict marks and syntax: {len(present)} changed files")

    try:
        rules = _script(HERE / "migration_steps.py")
        lineages = rules.steps(tree.root)
        for fault in rules.graph_faults(tree.root, lineages):
            # A broken chain stops every database, whoever broke it.
            report.fault(
                fault.file, fault.line, f"database step: {fault.text}", always=True
            )
        ledger = tree.tasks([["ledger"]])[0]
        if "broke" in ledger:
            report.unfinished.append(f"schemas named by steps: {ledger['broke']}")
        else:
            for fault in rules.schema_faults(tree.root, ledger["owners"], lineages):
                # A schema nobody creates stops every database, whoever wrote it.
                report.fault(
                    fault.file,
                    fault.line,
                    f"database step: {fault.text}",
                    always=fault.kind == "nowhere",
                )
        report.checked.append(
            f"database steps: {len(lineages)} chains (one head, predecessor, id); "
            + ("" if "broke" in ledger else "schemas named")
        )
    except SyntaxError as error:
        report.unfinished.append(f"database steps: {error.filename} does not parse")

    try:
        keys = _script(HERE / "command_key_kinds.py")
        files = list(tree.root.glob("packages/*/src/**/*.py"))
        for file, line, text in keys.faults(tree.root, files):
            report.fault(file, line, text)
        report.checked.append("one-time key kinds (by reading)")
    except (SyntaxError, ValueError, OSError) as error:
        report.unfinished.append(f"one-time key kinds: {error}")

    with ThreadPoolExecutor(2) as pool:
        for part in [
            pool.submit(_audit_actions, tree, report),
            pool.submit(_defined_twice, tree, report),
        ]:
            part.result()


def _audit_actions(tree: Tree, report: Report) -> None:
    # this checker's own script, so that the base is judged by the same reading
    _, out = tree.run(["-I", "-B", str(HERE / "audit_names.py"), str(tree.root)])
    if "audit names undeclared: " not in out:
        report.unfinished.append(f"audit actions declared: {out.strip()[-200:]}")
        return
    for said in out.splitlines():
        found = re.match(
            r"(UNDECLARED|WORKED OUT|WRITER REPLACED) ([^ :]+\.py):? (.*)", said
        )
        if found:
            report.fault(found[2], 1, f"audit action: {found[1].lower()}: {found[3]}")
    report.checked.append("audit actions written are declared (apps loaded)")


def _defined_twice(tree: Tree, report: Report) -> None:
    # this checker's own script, so that the base is judged by the same reading
    _, out = tree.run(["-I", "-B", str(HERE / "defined_twice.py"), str(tree.root)])
    if "names defined twice:" not in out:
        report.unfinished.append(f"names defined twice: {out.strip()[-200:]}")
        return
    for said in out.splitlines():
        found = re.match(r"([^:]+):(\d+) (.*)", said)
        if found:
            text = re.sub(r" is defined at \d+ too", " is defined twice", found[3])
            report.fault(found[1], int(found[2]), text)
    report.checked.append("names defined twice, classes str and Enum (by reading)")


def _cache(change: Change, kit: Path | None) -> Path:
    """One file for a base, kept in the repository's own git folder so every
    worktree shares it. Another checker or kit reads the base again."""
    mine = hashlib.sha256()
    for path in [Path(__file__), *sorted(HERE.glob("*_k*.py"))]:
        mine.update(path.read_bytes())
    mine.update((HERE / "migration_steps.py").read_bytes())
    mine.update((HERE / "every_fault.py").read_bytes())
    mine.update((HERE / "audit_names.py").read_bytes())
    for _, script, _ in RULES:  # their answers about the base are kept here too
        if (change.root / script).is_file():
            mine.update((change.root / script).read_bytes())
    for path in sorted(kit.glob("*.py")) if kit else []:
        mine.update(path.read_bytes())
    common = Path(change.git("rev-parse", "--git-common-dir").strip())
    if not common.is_absolute():
        common = change.root / common
    name = f"{change.base}-{mine.hexdigest()[:12]}.json"
    return common / "admission-base" / name


def _keep(path: Path, known: dict[str, Any]) -> None:
    """Written beside and renamed, so another check never reads half a file."""
    path.parent.mkdir(exist_ok=True)
    partial = path.with_suffix(f".{os.getpid()}")
    partial.write_text(json.dumps(known), encoding="utf-8")
    partial.replace(path)


def ask_base(
    change: Change,
    report: Report,
    held: Path,
    jobs: int,
    kernel: bool,
    wanted: dict[str, tuple[str, str]],
    kit: Path | None,
) -> set[str]:
    """Which findings the base has. What the head found says what to ask."""
    path = _cache(change, kit)
    known: dict[str, list[str]] = {"asked": [], "found": []}
    if path.is_file():
        known = json.loads(path.read_text(encoding="utf-8"))
    asked = set(known["asked"])
    modules = {m: wanted[m] for m in report.modules if f"module {m}" not in asked}
    scopes = sorted(s for s in report.scopes if f"scope {s}" not in asked)
    alone = sorted(f for f in report.alone if f"alone {f}" not in asked)
    apps = bool(
        kit
        and "apps" not in asked
        and any(
            f.text.startswith(_composed("main", change.root))
            for f in report.found.values()
        )
    )
    read = "read" not in asked
    if not (modules or scopes or alone or apps or read):
        return set(known["found"])
    root = change.base_tree(held)
    before = Tree(root, held, jobs, kernel)
    old = Report()
    with ThreadPoolExecutor(3) as pool:
        parts = [pool.submit(check_loading, before, old, modules, scopes, alone)]
        if read:
            parts.append(pool.submit(check_source, before, old, change.changed))
        if apps and kit:
            parts.append(pool.submit(check_apps, before, old, kit))
        for part in parts:
            part.result()
    asked |= {f"module {m}" for m in modules} | {f"scope {s}" for s in scopes}
    asked |= {f"alone {f}" for f in alone}
    asked |= {"read"} | ({"apps"} if apps else set())
    found = sorted(set(known["found"]) | set(old.found))
    # A part of the base that did not finish is asked again next time.
    if not old.unfinished:
        _keep(path, {**known, "asked": sorted(asked), "found": found})
    return set(found)


def find_kit(root: Path, said: str | None) -> Path | None:
    if said:
        kit = Path(said).resolve()
        return kit if (kit / "app_commands.py").is_file() else None
    for folder in root.parents:
        if (folder / KIT / "app_commands.py").is_file():
            return folder / KIT
    return None


def run_rule(script: str, rest: list[str]) -> int:
    """One rule's own script, where compiled parts that aren't built here stand
    in as they do for every load; it says which did."""
    native = _prepare()
    sys.argv = [script, *rest]
    sys.path.insert(0, str(Path(script).resolve().parents[1]))
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        for name in sorted(native.used):
            print(f"stood in: {name}")
    return 0


def main(argv: list[str]) -> int:
    if argv[1:2] == ["--run"]:
        return run_rule(argv[2], argv[3:])
    if argv[1:2] == ["--serve"]:
        return serve(Path(argv[2]), argv[3])
    sys.dont_write_bytecode = True  # nothing is written into a worktree
    parser = argparse.ArgumentParser(description="Admission check of a head.")
    parser.add_argument("base", help="what changed since this revision is checked")
    parser.add_argument("--all", action="store_true", help="standing faults count")
    parser.add_argument("--kit", default=os.environ.get("ADMISSION_KIT"))
    parser.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) - 2))
    said = parser.parse_args(argv[1:])
    started = time.monotonic()
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if top.returncode:
        print("admission check: run it inside a worktree")
        return 2
    root = Path(top.stdout.strip()).resolve()
    if importlib.util.find_spec("sqlalchemy") is None:
        print("admission check: this interpreter lacks Starter's dependencies (PYTHON)")
        return 2
    change = Change(root, said.base)
    head = change.git("rev-parse", "--short=9", "HEAD").strip()
    dirty = change.git("status", "--porcelain").strip()
    wanted = modules_to_import(change)
    packages = changed_packages(change)
    dependents = _with_dependents(
        root,
        packages
        + [
            Path(n).parts[1]
            for n in [*change.changed, *change.deleted]
            if re.fullmatch(r"packages/[^/]+/pyproject\.toml", n)
        ],
    )
    kit = find_kit(root, said.kit)
    kernel = not any(n.startswith("packages/dotmac-kernel/") for n in change.changed)
    report = Report()
    standing: list[Found] = []
    took: list[str] = []
    with tempfile.TemporaryDirectory(prefix="adm_") as scratch:
        held = Path(scratch).resolve()
        tree = Tree(root, held, said.jobs, kernel)

        def timed(name: str, function: Any, *args: Any) -> None:
            began = time.monotonic()
            function(*args)
            took.append(f"{name} {time.monotonic() - began:.0f} s")

        with ThreadPoolExecutor(3) as pool:
            parts = [
                pool.submit(
                    timed,
                    "loading",
                    check_loading,
                    tree,
                    report,
                    wanted,
                    [*packages, ""],
                    dependents,
                ),
                pool.submit(
                    timed, "reading", check_source, tree, report, change.changed
                ),
            ]
            parts.append(
                pool.submit(
                    timed, "rules", check_rules, tree, report, change, held, kit
                )
            )
            if kit:
                parts.append(pool.submit(timed, "apps", check_apps, tree, report, kit))
            else:
                report.unchecked.append(
                    "the three apps composed, commands, actions, rights pack and "
                    "imports inside functions: the keepers' kit was not found (--kit)"
                )
            for part in parts:
                part.result()
        judged = {k: f for k, f in report.found.items() if not f.always}
        if judged and not said.all:
            began = time.monotonic()
            old = ask_base(change, report, held, said.jobs, kernel, wanted, kit)
            standing = [f for k, f in judged.items() if k in old]
            took.append(f"the base {time.monotonic() - began:.0f} s")
    faults = [f for f in report.found.values() if f not in standing]
    report.unchecked.append(
        "anything that needs a database, a request or a test: what a press does, "
        "steps applied, rights of a real sign-in"
    )
    print(
        f"admission check of {head}{' + uncommitted changes' if dirty else ''} "
        f"since {change.base[:9]}: {len(change.changed)} changed files, "
        f"{time.monotonic() - started:.0f} s ({', '.join(took)})"
    )
    for line in sorted(report.checked):
        print(f"checked      {line}")
    for line in dict.fromkeys(report.unchecked):
        print(f"not checked: {line}")
    for line in dict.fromkeys(report.unfinished):
        print(f"not finished: {line}")
    if standing:
        print(f"standing, in the base too ({len(standing)}; --all fails them):")
        for f in sorted(standing, key=lambda f: (f.file, f.line)):
            print(f"  {f.file}:{f.line}  {f.text}")
    for f in sorted(faults, key=lambda f: (f.file, f.line)):
        print(f"FAULT {f.file}:{f.line}  {f.text}")
    if report.unfinished and not faults:
        did = "; ".join(dict.fromkeys(u.split(":")[0] for u in report.unfinished))
        print(f"NOT JUDGED: did not finish: {did}")
        return 2
    print(
        f"{len(faults)} fault(s): "
        + ("NOT admitted" if faults else "admitted, within what was checked")
    )
    return 1 if faults else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception:  # its own fault is not a verdict on the head
        traceback.print_exc()
        print("admission check: it could not run; the head is not judged")
        sys.exit(2)
