#!/usr/bin/env python3
"""Every module, put together ALONE with what its manifest requires, starts.

Importing a manifest is not starting: the start reads every name the modules
declare against each other (rights, lists, money checks, kinds), so a name of a
module that isn't there stops it only then. Here each module code of each
package is composed by ``create_app`` with the codes of its ``dependencies``
and ``tenant_dependencies``, their links, and the kernel's own places and
calendar, and no other module. Declarations only: no database, no server, no
test.

Which manifest of a package is composed is read from the apps' own lists
(``app/example/modules.py``, ``app/assembly.py``): the variant they load. A
package they don't name gives its ``module``.

Not seen: pages and routes (the web surfaces are not mounted), anything an
application binds for itself, and a Python package a module imports without
declaring it (every package of the tree can be imported here).

    python scripts/start_alone.py [tree]

``--off`` asks the other question instead: the example application with each
module that may be switched off switched off once, with what needs it. It
stops at the start, or a button or a part of a record's page is still there
for a module that is off. Not part of the plain run: one start of the whole
application takes some 20 seconds of one processor and 1 GB, so the pass takes
18 minutes on a busy Mac (28 December). It runs once for a candidate.

    python scripts/start_alone.py --off [tree]

Exit 1 where a module stops for another reason than something this environment
lacks (``MISSING_HERE``).
"""

from __future__ import annotations

import ast
import importlib
import importlib.abc
import importlib.util
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

#: What is not installed where this runs. Never a real fault of the tree.
MISSING_HERE = re.compile(r"No module named '(paramiko|urllib3)\b")
APP_LISTS = ("app/example/modules.py", "app/assembly.py", "app/example/assembly.py")
#: Always in an application, and no package of its own.
KERNEL = (
    ("dotmac_kernel.places_web", "places_modules"),
    ("dotmac_kernel.calendar_web", "calendar_module"),
)


def packages(root: Path) -> set[str]:
    """The import name of every package with a source tree."""
    return {
        q.name for q in root.glob("packages/*/src/*") if (q / "__init__.py").exists()
    }


def _imports(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """Name in the file to (module, attribute) it was imported from."""
    said: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                said[alias.asname or alias.name] = (node.module, alias.name)
    return said


def _recipes_in(tree: ast.Module) -> list[tuple[str, Any]]:
    """``(package, recipe)`` of each entry of a list or dict in one file."""
    found: list[tuple[str, Any]] = []
    imported = _imports(tree)
    assigned = {
        t.id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        for t in node.targets
        if isinstance(t, ast.Name)
    }

    def dotted(node: ast.expr) -> str:
        if isinstance(node, ast.Attribute):
            base = dotted(node.value)
            return f"{base}.{node.attr}" if base else ""
        return node.id if isinstance(node, ast.Name) else ""

    def read(node: ast.expr, seen: frozenset[str] = frozenset()) -> Any:
        if isinstance(node, ast.Name):
            if node.id in imported:
                return ["from", *imported[node.id]]
            if node.id in assigned and node.id not in seen:
                return read(assigned[node.id], seen | {node.id})
        elif isinstance(node, ast.Attribute):
            said = dotted(node)
            if said.startswith("dotmac_"):
                module, _, attribute = said.rpartition(".")
                return ["from", module, attribute]
        elif isinstance(node, ast.Call) and len(node.args) == 1:
            argument = read(node.args[0], seen)
            if argument is None:
                return None
            if isinstance(node.func, ast.Name) and node.func.id in imported:
                module, attribute = imported[node.func.id]
                if module.startswith("dotmac_"):
                    return ["call", [module, attribute], argument]
            return ["drop", argument]
        return None

    def package_of(recipe: Any) -> str:
        if recipe[0] == "from":
            return str(recipe[1]).split(".")[0]
        return package_of(recipe[-1])

    entries: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.List | ast.Tuple):
            entries += node.elts
        elif isinstance(node, ast.Dict):
            entries += [v for v in node.values if v is not None]
    for entry in entries:
        recipe = read(entry)
        if recipe and package_of(recipe).startswith("dotmac_"):
            found.append((package_of(recipe), recipe))
    return found


def recipes(root: Path) -> dict[str, list[Any]]:
    """Package to the manifest expressions the apps load from it. A recipe is
    ``["from", module, attribute]``, ``["call", function, argument]`` or
    ``["drop", argument]`` (a wrapper the application adds itself)."""
    found: dict[str, list[Any]] = {}
    for name in APP_LISTS:
        path = root / name
        if path.is_file():
            for package, recipe in _recipes_in(ast.parse(path.read_text())):
                found.setdefault(package, []).append(recipe)
    return found


# ── In a process of its own ────────────────────────────────────────────────


def _made(recipe: Any, package: str) -> Any:
    if recipe[0] == "from":
        module = importlib.import_module(recipe[1])
        found = getattr(module, recipe[2], None)
        return (
            found
            if found is not None
            else importlib.import_module(f"{recipe[1]}.{recipe[2]}")
        )
    if recipe[0] == "drop":
        return _made(recipe[1], package)
    module_name, function = recipe[1]
    inner = _made(recipe[2], package)
    if module_name.split(".")[0] != package:  # another package's addition
        return inner
    return getattr(importlib.import_module(module_name), function)(inner)


def _takes_numbers(manifest: Any) -> bool:
    try:
        from dotmac_kernel.record_numbers import takes_numbers
    except ImportError:  # a tree from before the start asked
        return False
    return takes_numbers(manifest)


def _list(asked: dict[str, Any]) -> list[dict[str, Any]]:
    """The module codes of one package and what each requires."""
    from dotmac_kernel.modules import ModuleManifest

    package = asked["package"]
    out: dict[str, dict[str, Any]] = {}

    def keep(manifest: Any, recipe: Any) -> None:
        if not isinstance(manifest, ModuleManifest) or manifest.joins:
            return
        out[manifest.code] = {
            "code": manifest.code,
            "package": package,
            "recipe": recipe,
            "needs": [
                *manifest.dependencies,
                *manifest.tenant_dependencies,
                # the start refuses it without (record_numbers.check_numbers)
                *(("numbering",) if _takes_numbers(manifest) else ()),
            ],
        }

    for recipe in asked["recipes"]:
        keep(_made(recipe, package), recipe)
    if not out:
        for name in (f"{package}.manifest", package):
            try:
                found = getattr(importlib.import_module(name), "module", None)
            except ModuleNotFoundError as error:
                if error.name == name:
                    continue
                raise
            keep(found, ["from", name, "module"])
            if out:
                break
    return list(out.values())


def _host(modules: list[Any]) -> Any:
    """What any application gives its modules, whichever it takes: a place for
    files, the import host and the export ports where the files module brings
    none. Returns the application's own manifest."""
    from dotmac_kernel.contributions import Contribution
    from dotmac_kernel.modules import ModuleManifest

    codes = {m.code for m in modules}
    contributions: list[Any] = []
    storage = None
    if importlib.util.find_spec("dotmac_files") is not None:
        import dotmac_files

        storage = dotmac_files.LocalDiskStorageProvider(Path("/nonexistent"))
        dotmac_files.install_storage(storage)
    if "imports" in codes and not {"files", "durable_timers"} <= codes:
        from dotmac_imports.host import HOST_POINT, ImportHost

        contributions.append(
            Contribution(HOST_POINT, ImportHost(storage=None, start=print))
        )
    if "reporting" in codes and "files" not in codes:
        from dotmac_reporting.platform import install_platform_exports

        install_platform_exports(storage)
    return ModuleManifest(
        code="alone_host",
        version="0.0.0",
        dependencies=("imports",) if "imports" in codes else (),
        contributions=tuple(contributions),
    )


def _start(asked: dict[str, Any]) -> None:
    from dotmac_kernel import create_app
    from dotmac_kernel.api_documentation import environment_api_documentation_policy
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.planes import (
        ModulePlane,
        ModulePlaneSelection,
        supported_plane_sets,
    )
    from dotmac_kernel.prerequisites import PrerequisiteBinding
    from dotmac_kernel.surface_selection import SELECT_ALL

    modules = [_made(recipe, package) for package, recipe in asked["modules"]]
    for name, attribute in KERNEL:
        made = getattr(importlib.import_module(name), attribute)()
        modules += made if isinstance(made, list | tuple) else [made]
    modules.append(_host(modules))
    planes = []
    for manifest in modules:
        sets = supported_plane_sets(manifest)
        if len(sets) > 1:
            tenant = [one for one in sets if ModulePlane.TENANT in one] or sets
            planes.append(ModulePlaneSelection(manifest.code, min(tenant, key=len)))
    bindings = tuple(
        PrerequisiteBinding(name, "alone_0001", "application")
        for name in sorted(
            {n for m in modules for n in getattr(m, "runtime_requires", ())}
        )
    )
    create_app(
        ProductAssemblySpec(
            name="alone",
            modules=modules,
            module_planes=tuple(planes),
            prerequisite_bindings=bindings,
            surface_selection=SELECT_ALL,
            api_documentation=environment_api_documentation_policy(),
            web_enabled=False,
            public_route_paths=frozenset(
                route.path
                for m in modules
                for declared in getattr(m, "public_routes", ())
                for route in declared.router.routes
            ),
        )
    )


class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """The compiled parts are not built where this runs; a start only needs
    them to import."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name.startswith("dotmac_") and name.endswith("._native"):
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module: Any) -> None:
        pass


def _needing(modules: Any, code: str) -> set[str]:
    """``code`` and every module that needs it."""
    from dotmac_kernel.module_choice import needed_by

    off = {code}
    while (
        more := {
            user
            for need, users in needed_by(modules, off).items()
            if need in off
            for user in users
        }
        - off
    ):
        off |= more
    return off


def _start_without(code: str) -> tuple[str, list[str]]:
    """Runs in a fork of the loaded process: (module, what is wrong)."""
    from dataclasses import replace

    from dotmac_kernel.app_factory import create_app

    from app.example.assembly import assembly

    off = _needing(assembly.modules, code)
    try:
        app = create_app(
            replace(
                assembly,
                disabled_modules=frozenset(off | set(assembly.disabled_modules)),
            )
        )
    except BaseException as error:
        said = " ".join(str(error).split())[:300]
        return code, [f"STOPS: {type(error).__name__}: {said}"]
    lists = app.state.list_registry
    records = app.state.record_registry
    wrong = [
        f"button stays: {spec.code}.{action.code} needs {action.needs_module}"
        for spec in lists.lists()
        if lists.owner(spec.code) not in off
        for action in spec.actions
        if action.needs_module in off
    ]
    wrong += [
        f"part of a page stays: {spec.kind}.{part.key} needs {part.needs_module}"
        for spec in records.records()
        if records.owner(spec.kind) not in off
        for part in spec.sections
        if getattr(part, "needs_module", "") in off
    ]
    return code, wrong


def _switched_off() -> None:
    """In a child process: load the example once, start it once per module."""
    import multiprocessing

    from app.example.assembly import assembly

    codes = sorted(
        # a legacy feature manifest has a name and no code
        getattr(m, "code", None) or m.name
        for m in assembly.modules
        if not getattr(m, "joins", ()) and not getattr(m, "stays_on", "")
    )
    faults = 0
    fork = multiprocessing.get_context("fork")
    # one start a fork: nothing one composition installed reaches the next
    # each start holds about 1 GB and one processor: not all of them at once
    with fork.Pool(min(4, os.cpu_count() or 4), maxtasksperchild=1) as pool:
        for code, wrong in pool.imap(_start_without, codes, chunksize=1):
            for said in wrong:
                print(f"off {code}: {said}", flush=True)
            faults += bool(wrong)
    print(f"{len(codes)} modules switched off once; {faults} with a fault", flush=True)
    sys.exit(1 if faults or not codes else 0)


def child() -> None:
    asked = json.loads(sys.stdin.read())
    sys.meta_path.insert(0, _Native())
    try:
        if asked["do"] == "off":
            _switched_off()
        elif asked["do"] == "list":
            print("\nFOUND " + json.dumps(_list(asked)))
        else:
            _start(asked)
    except SystemExit:
        raise
    except BaseException as error:
        # printed here: the kernel's log keeps an error's words to itself
        said = " ".join(str(error).split())[:300]
        print(f"\nSTOPPED {type(error).__name__}: {said}")
        sys.exit(1)


# ── The parent ─────────────────────────────────────────────────────────────


def _environment(root: Path) -> dict[str, str]:
    """A child's whole environment: the tree's own sources, no database."""
    path = os.pathsep.join(
        [str(root), *(str(p) for p in sorted(root.glob("packages/*/src")))]
    )
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "PYTHONPATH": path,
        "PYTHONDONTWRITEBYTECODE": "1",
        "ENVIRONMENT": "test",
        "DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:1/x",
    }


def run(root: Path, asked: dict[str, Any]) -> tuple[str, str]:
    """(what it printed, why it stopped or "")."""
    env = _environment(root)
    try:
        done = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--child"],
            input=json.dumps(asked),
            capture_output=True,
            text=True,
            cwd=root,
            env=env,
            timeout=90,
        )
    except subprocess.TimeoutExpired:
        return "", "no answer within 90 seconds"
    if done.returncode == 0:
        return done.stdout, ""
    if "\nSTOPPED " in done.stdout:
        return done.stdout, done.stdout.rsplit("\nSTOPPED ", 1)[1].strip()
    lines = done.stderr.strip().splitlines()
    return done.stdout, lines[-1][:300] if lines else "stopped without a word"


def main_off(root: Path) -> int:
    """The second question; what the child finds is printed as it is found."""
    child_process = subprocess.Popen(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--child"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=root,
        env=_environment(root),
    )
    out, _ = child_process.communicate(json.dumps({"do": "off"}))
    # the application's own log lines are not findings
    print("\n".join(x for x in out.splitlines() if not x.startswith('{"timestamp')))
    return child_process.returncode


def main(root: Path) -> int:
    known = packages(root)
    every = known - {"dotmac_kernel"}
    loaded = recipes(root)
    with_manifest = sorted(
        name
        for name in every
        if name in loaded
        or next((root / "packages").glob(f"*/src/{name}/manifest.py"), None)
    )
    with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as pool:
        listed = list(
            pool.map(
                lambda name: run(
                    root,
                    {
                        "do": "list",
                        "package": name,
                        "recipes": loaded.get(name, []),
                    },
                ),
                with_manifest,
            )
        )
        stopped: dict[str, str] = {}
        codes: dict[str, dict[str, Any]] = {}
        for name, (out, why) in zip(with_manifest, listed, strict=True):
            if why:
                stopped[name] = why
                continue
            for entry in json.loads(out.rsplit("\nFOUND ", 1)[1]):
                codes[entry["code"]] = entry
        kernel_codes = {"places", "regions", "calendar"}
        # a package that can't be imported gives none of its codes
        unloaded = dict(stopped)

        def one(code: str) -> tuple[str, str]:
            wanted, waiting, unknown = [code], [code], []
            while waiting:
                for need in codes[waiting.pop()]["needs"]:
                    if need in codes and need not in wanted:
                        wanted.append(need)
                        waiting.append(need)
                    elif need not in codes and need not in kernel_codes:
                        unknown.append(need)
            if unknown:
                said = f"requires modules nothing gives: {sorted(set(unknown))}"
                # its reason is that of the package that would give them
                why = [unloaded.get(f"dotmac_{u}", "") for u in unknown]
                return code, " ".join([said, *why]).strip()
            return code, run(
                root,
                {
                    "do": "start",
                    "modules": [
                        [codes[c]["package"], codes[c]["recipe"]] for c in wanted
                    ],
                },
            )[1]

        for code, why in pool.map(one, sorted(codes)):
            if why:
                stopped[code] = why
    faults = {k: v for k, v in stopped.items() if not MISSING_HERE.search(v)}
    for name, why in sorted(stopped.items()):
        said = "STOPS" if name in faults else "not in this environment"
        print(f"{said}: {name}: {why}")
    print(
        f"{len(codes)} modules of {len(with_manifest)} packages; "
        f"{len(faults)} stop at the start, "
        f"{len(stopped) - len(faults)} need what is not installed here"
    )
    return 1 if faults or not codes else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--child"]:
        child()
    else:
        said = [a for a in sys.argv[1:] if a != "--off"]
        given = said[0] if said else Path(__file__).resolve().parents[1]
        asked = main_off if "--off" in sys.argv[1:] else main
        sys.exit(asked(Path(given).resolve()))
