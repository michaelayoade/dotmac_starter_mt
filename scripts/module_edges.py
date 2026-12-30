"""Named, downward module imports (ADR-0024 section 16): the checker.

`tests/architecture/test_module_edges.py` runs it and its planted faults;
`scripts/module_catalog.py --figures` counts what manifests leave unsaid.

    python scripts/module_edges.py                every finding, exit 1
    python scripts/module_edges.py --write        the lines the import contracts
        need, written into pyproject.toml: a link file's from its ``joins``, a
        whole package's from its manifests (one they don't say goes)
    python scripts/module_edges.py --base <rev>   only new ones fail, so the
        number never rises. Exit 2: <rev> can't be judged. A finding that names
        lists is one per name. An edge a manifest doesn't declare is said once,
        by `scripts/import_rule.py`, line by line. Needs this project's
        environment: the public names are read by importing.
    python scripts/module_edges.py --joined <rev>  findings in migration files
        that stand unchanged at <rev> (nobody may change them) are said on one
        line of their own, still counted. ``--base`` implies it.

The base is judged in a process of its own, with only its packages on the path:
the public names are its own, so a name taken off a front door is a new finding.
`--pieces [root]` prints what stands in a tree, for that process or to be kept;
`--before <file>` compares with such a kept answer.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import importlib.abc
import importlib.util
import inspect
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator
from functools import cache
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT = Path(__file__).resolve().parents[1]

KERNEL = "dotmac_kernel"
FOUNDATIONS = frozenset({KERNEL, "dotmac_ui"})
# Root packages that are not layered, besides the ``dotmac_connector_*`` family.
NOT_LAYERED = frozenset({"app", "dotmac_deployment_foundation"})
CONNECTOR_PREFIX = "dotmac_connector_"
# Tool and contract packages: no manifest, no lineage, held by their own
# forbidden contracts.
TOOL_PACKAGES = frozenset(
    {
        "dotmac_app_sync",
        "dotmac_deploy_agent",
        "dotmac_runner_transport",
        "dotmac_runner_transport_github_actions",
    }
)
# Flow packages are not independence members. Each names every module it may
# import, so a new flow cannot import whatever lies below it.
FLOW_IMPORTS: dict[str, frozenset[str]] = {
    "dotmac_money_flows": frozenset(
        {
            "dotmac_billing",
            "dotmac_durable_timers",
            "dotmac_integration",
            "dotmac_payments",
        }
    ),
    "dotmac_support_flows": frozenset(
        {
            "dotmac_forms",
            "dotmac_operational_escalations",
            "dotmac_party",
            "dotmac_response_obligations",
            "dotmac_surveys",
            "dotmac_ticketing",
            "dotmac_workforce",
        }
    ),
}
# A second import package shipped inside one distribution is not a module edge.
SAME_DISTRIBUTION = frozenset({("dotmac_learning", "dotmac_learning_bank_rules")})

# Known drift, fixed at each package's next release. Exact on both sides: once a
# manifest is corrected, its entry here fails until it is removed.
#   (imported but not declared, declared but not imported)
MANIFEST_DRIFT: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "dotmac_fulfillment": (frozenset(), frozenset({"dotmac_durable_timers"})),
}

_EDGE = re.compile(r"^(dotmac_[a-z_]+)\.\*\* -> (dotmac_[a-z_]+)$")
# A link file may name the modules it joins, one line per module.
# The right side is the module really imported: the contracts match it exactly.
_LINK_EDGE = re.compile(
    r"^(dotmac_[a-z_]+)\.([a-z0-9_.]+) -> (dotmac_[a-z_]+)((?:\.[a-z0-9_]+)*)$"
)
_FLOW = "dotmac_money_flows"
_MONEY_CONTRACT = "Modules and connectors must not import money flows"
#: The only modules that may import money-flows: they ask it for charges. By
#: name here and never read from the layers, so that a module's place in that
#: list opens nothing.
MAY_IMPORT_MONEY_FLOWS = frozenset(
    {
        "dotmac_collections",
        "dotmac_sales",
        "dotmac_service_changes",
        "dotmac_subscriptions",
        "dotmac_usage_rating",
    }
)
_WRITTEN = "# Links (``joins=``): written by scripts/module_edges.py --write."
_DYNAMIC_IMPORTERS = frozenset(
    {
        "import_module",
        "__import__",
        "find_spec",
        "resolve_name",
        "import_string",
        "importorskip",
    }
)


def _config(root: Path) -> dict:
    text = (root / "pyproject.toml").read_text("utf-8")
    return tomllib.loads(text)["tool"]["importlinter"]


def _contract(config: dict, kind: str, name: str) -> dict:
    return next(
        c for c in config["contracts"] if c["type"] == kind and c["name"] == name
    )


def _layers(config: dict) -> list[str]:
    contract = _contract(config, "layers", "Modules import downward only")
    return [m.strip() for line in contract["layers"] for m in line.split("|")]


def _independence(config: dict) -> dict:
    return _contract(config, "independence", "Modules are independent of each other")


@cache
def _package_dirs(root: Path) -> dict[str, Path]:
    """Import package name -> distribution directory."""
    return {
        path.name: path.parent.parent
        for path in root.glob("packages/*/src/*")
        if path.is_dir() and path.name.startswith("dotmac_") and _holds_code(path)
    }


def _holds_code(source: Path) -> bool:
    """False for a retired module: only its migration history is left. One file
    anywhere else makes it a package again, held by every rule."""
    history = source / "migrations" / "versions"
    return any(history not in path.parents for path in source.rglob("*.py"))


@cache
def _parsed(text: str) -> ast.Module:
    """Parsed once per text and run, and only read afterwards: the checker walks
    every module several times, and each planted copy again. A file that changed
    is another text."""
    return ast.parse(text)


@cache
def _nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Every node of a tree, walked once: each tree is read many times."""
    return tuple(ast.walk(tree))


def _trees(source: Path) -> Iterator[tuple[Path, ast.Module]]:
    for path in sorted(source.rglob("*.py")):
        yield path, _parsed(path.read_text("utf-8"))


def _call_name(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _imports(
    tree: ast.Module,
) -> Iterator[tuple[str, str, tuple[str, ...] | None]]:
    """``(how, dotted module, names)``; how is ``from``, ``import`` or ``text``."""
    for node in _nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield "import", alias.name, None
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield "from", node.module, tuple(a.name for a in node.names)
        elif isinstance(node, ast.Call) and _call_name(node) in _DYNAMIC_IMPORTERS:
            values = [*node.args[:1], *(k.value for k in node.keywords)]
            for value in values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    yield "text", value.value, None


#: A manifest, or the kernel's builder of one from record kinds.
_BUILDERS = frozenset({"ModuleManifest", "module_manifest"})


def _joins(call: ast.AST) -> tuple[str, ...]:
    """What a link's manifest says it joins; empty for any other node."""
    if not (
        isinstance(call, ast.Call)
        and _call_name(call) in ("ModuleManifest", "module_manifest")
    ):
        return ()
    for keyword in call.keywords:
        if keyword.arg == "joins" and isinstance(keyword.value, ast.Tuple):
            return tuple(
                e.value for e in keyword.value.elts if isinstance(e, ast.Constant)
            )
    return ()


def _said_once(tree: ast.Module, value: ast.expr) -> str | None:
    """A literal, or a name assigned once, at the top of the same file, to one."""
    if isinstance(value, ast.Name):
        held = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign | ast.AnnAssign)
            for target in getattr(node, "targets", [getattr(node, "target", None)])
            if isinstance(target, ast.Name) and target.id == value.id
        ]
        value = held[0] if len(held) == 1 else value
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    return None


def _links(source: Path) -> dict[Path, tuple[str | None, tuple[str, ...]]]:
    """The files that declare ``joins``: ``path -> (link code, joined codes)``.
    Only they are excepted from the rules on a package's edges."""
    found = {}
    for path, tree in _trees(source):
        for call in _nodes(tree):
            if joins := _joins(call):
                code = next(
                    (
                        _said_once(tree, k.value)
                        for k in call.keywords
                        if k.arg == "code"
                    ),
                    None,
                )
                found[path] = (code, joins)
    return found


def _keywords(tree: ast.Module, call: ast.Call) -> dict[str | None, ast.expr]:
    """What a manifest is built with: the call's own keywords, and those of a
    dictionary written out in the same file (``{...}`` or ``dict(...)``) and
    passed as ``**name``."""
    said: dict[str | None, ast.expr] = {}
    for keyword in call.keywords:
        if keyword.arg is not None or not isinstance(keyword.value, ast.Name):
            continue
        for node in tree.body:
            if not isinstance(node, ast.Assign | ast.AnnAssign):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not any(
                isinstance(t, ast.Name) and t.id == keyword.value.id for t in targets
            ):
                continue
            if isinstance(node.value, ast.Call) and _call_name(node.value) == "dict":
                said.update((k.arg, k.value) for k in node.value.keywords if k.arg)
            elif isinstance(node.value, ast.Dict):
                said.update(
                    (key.value, value)
                    for key, value in zip(
                        node.value.keys, node.value.values, strict=True
                    )
                    if isinstance(key, ast.Constant)
                )
    said.update((k.arg, k.value) for k in call.keywords if k.arg is not None)
    return said


def _manifest(source: Path) -> tuple[str | None, str | None, list[str]]:
    """``(code, short_code, dependencies)`` of the package's own manifest, read
    statically: the one in ``manifest.py``, else the first that says a code."""
    own = source / "manifest.py"
    for _path, tree in sorted(_trees(source), key=lambda found: found[0] != own):
        for node in _nodes(tree):
            if isinstance(node, ast.Call) and _call_name(node) in _BUILDERS:
                kw = _keywords(tree, node)
                code = _said_once(tree, kw["code"]) if "code" in kw else None
                if code is None or "joins" in kw:
                    continue
                short = (
                    _said_once(tree, kw["short_code"]) if "short_code" in kw else None
                )
                deps = (
                    list(ast.literal_eval(kw["dependencies"]))
                    if "dependencies" in kw
                    else []
                )
                return code, short, deps
    return None, None, _merged_dependencies(source)


def _merged_dependencies(source: Path) -> list[str]:
    """Dependencies a package adds to a manifest it republishes.

    Ticket screens build ``replace(core_module, ...)``: no literal ``code``, and
    ``dependencies=(*core_module.dependencies, "records")``.
    Without this the checker read that as declaring nothing, so an added edge
    could not be declared at all. Only literal names count; the starred part is
    the republished module's own.
    """
    return [
        element.value
        for _path, tree in _trees(source)
        for call in _nodes(tree)
        if isinstance(call, ast.Call) and _call_name(call) == "replace"
        for keyword in call.keywords
        if keyword.arg == "dependencies" and isinstance(keyword.value, ast.Tuple)
        for element in keyword.value.elts
        if isinstance(element, ast.Constant)
    ]


def _beside_dependencies(source: Path) -> dict[Path, set[str]]:
    """What a ``replace(..., dependencies=...)`` below the package's own
    manifest declares, by the directory it stands in: it covers the files there
    and no others (``dotmac_ticketing.screens``). Only literal names count."""
    found: dict[Path, set[str]] = {}
    for path, tree in _trees(source):
        if path.parent == source:
            continue
        for call in _nodes(tree):
            if not (isinstance(call, ast.Call) and _call_name(call) == "replace"):
                continue
            for keyword in call.keywords:
                if keyword.arg == "dependencies" and isinstance(
                    keyword.value, ast.Tuple
                ):
                    found.setdefault(path.parent, set()).update(
                        e.value
                        for e in keyword.value.elts
                        if isinstance(e, ast.Constant)
                    )
    return found


#: What a manifest needs: for every plane, or for the tenant plane only.
_NEEDS = ("dependencies", "tenant_dependencies")

#: What builds a manifest; ``dependencies=`` elsewhere is something else.
_MANIFEST_CALLS = frozenset({"ModuleManifest", "replace", "module_manifest"})


def manifest_values(
    tree: ast.Module, names: tuple[str, ...]
) -> Iterator[tuple[str, str, int]]:
    """``(field, text, line)`` for each literal text a manifest of this file says
    under ``names``: as a keyword, a dict key or ``held["name"] = ...``."""
    for node in ast.walk(tree):
        pairs: list[tuple[object, ast.AST]] = []
        if isinstance(node, ast.Call) and _call_name(node) in _MANIFEST_CALLS:
            pairs = [(k.arg, k.value) for k in node.keywords]
        elif isinstance(node, ast.Dict):
            pairs = [
                (key.value, value)
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant)
            ]
        elif isinstance(node, ast.Assign):
            pairs = [
                (target.slice.value, node.value)
                for target in node.targets
                if isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
            ]
        for name, value in pairs:
            if name not in names:
                continue
            for said in ast.walk(value):
                if isinstance(said, ast.Constant) and isinstance(said.value, str):
                    yield str(name), said.value, said.lineno


def _companions(source: Path) -> dict[str, set[Path]]:
    """Dependency code to what the declarations of it cover: the file that says
    it, or below the package's own folder that whole folder
    (``dotmac_ticketing.screens``)."""
    found: dict[str, set[Path]] = {}
    for path, tree in _trees(source):
        scope = path if path.parent == source else path.parent
        for _name, code, _line in manifest_values(tree, _NEEDS):
            found.setdefault(code, set()).add(scope)
    return found


def _own_dependencies(source: Path) -> set[str]:
    """What the package's own manifest says: it covers every file."""
    said = set(_manifest(source)[2])
    own = source / "manifest.py"
    if own.is_file():
        tree = _parsed(own.read_text("utf-8"))
        found = manifest_values(tree, ("tenant_dependencies",))
        said |= {code for _name, code, _line in found}
    return said


def uncovered(source: Path, codes: set[str], files: set[Path]) -> list[Path]:
    """The files importing a module of ``codes`` that no declaration covers."""
    if _own_dependencies(source) & codes:
        return []
    scopes = {
        s for code, held in _companions(source).items() if code in codes for s in held
    }

    def covered(path: Path) -> bool:
        return path in scopes or bool(scopes & set(path.parents))

    # A piece's helper: imported inside the package, and only by covered files.
    return sorted(
        p
        for p in files
        if not covered(p)
        and not ((users := _importers(source, p)) and all(map(covered, users)))
    )


def _importers(source: Path, file: Path) -> set[Path]:
    """The files of this package that import ``file``."""
    parts = file.relative_to(source.parent).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    wanted = ".".join(parts)
    found = set()
    for path, tree in _trees(source):
        for how, dotted, names in _imports(tree):
            if dotted == wanted or (
                how == "from" and wanted in {f"{dotted}.{n}" for n in names or ()}
            ):
                found.add(path)
    return found - {file}


def _republished(source: Path, code: str | None) -> set[str]:
    """The packages whose manifest this one publishes as its own: it declares no
    module code and imports their ``module``. They are one module to the
    registry, which refuses a module that depends on itself, so there is no
    manifest dependency to declare for that edge (the requirement, the release
    allowlist and the named line are still required)."""
    if code is not None:
        return set()
    return {
        dotted
        for _path, tree in _trees(source)
        for how, dotted, names in _imports(tree)
        if how == "from" and names and "module" in names
    }


def named_links(source: Path) -> dict[Path, set[str]]:
    """The named links of a package, by the file declaring them: a link's code
    (``joins``), or the name of a ``with_...`` piece. An extra in pyproject
    stands for one of these."""
    found = {p: {code} for p, (code, _) in _links(source).items() if code}
    for path, tree in _trees(source):
        if path in found:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                names = [node.name]
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                names = [
                    target.id
                    for target in getattr(node, "targets", [getattr(node, "target", 0)])
                    if isinstance(target, ast.Name)
                ]
            else:
                continue
            for name in names:
                if said := re.fullmatch(r"(?:module_)?with_([a-z_]+)", name):
                    found.setdefault(path, set()).add(said[1])
    return found


def _declared_requirements(package: Path) -> set[str]:
    data = tomllib.loads((package / "pyproject.toml").read_text("utf-8"))
    poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
    project = data.get("project", {}).get("dependencies", [])
    names = [*poetry, *(re.split(r"[\s<>=~!\[(;]", item)[0] for item in project)]
    return {n.replace("-", "_") for n in names if n.startswith("dotmac-")}


def _pair_requirements(package: Path, links: set[str]) -> set[str]:
    """Optional requirements in an extra named after one of the package's own
    named links: what that link needs, never an ordinary requirement."""
    data = tomllib.loads((package / "pyproject.toml").read_text("utf-8"))
    poetry = data.get("tool", {}).get("poetry", {})
    optional = {
        name
        for name, value in poetry.get("dependencies", {}).items()
        if isinstance(value, dict) and value.get("optional") is True
    }
    return {
        name.replace("-", "_")
        for extra, names in poetry.get("extras", {}).items()
        if extra in links
        for name in names
        if name in optional and name.startswith("dotmac-")
    }


def _released_requirements(root: Path, package: Path) -> set[str] | None:
    allowlist = json.loads((root / ".github/release-modules.json").read_text("utf-8"))
    for entry in allowlist["modules"].values():
        if entry["package_dir"] == f"packages/{package.name}":
            requires = entry["wheel_contents"]["allowed_requires"]
            return {n.replace("-", "_") for n in requires if n.startswith("dotmac-")}
    return None


def _is_table_bearing(value: object) -> bool:
    if inspect.ismodule(value):
        return True
    if isinstance(value, list | tuple | set | frozenset):
        return any(_is_table_bearing(item) for item in value)
    if isinstance(value, dict):
        return any(_is_table_bearing(item) for item in value.values())
    if type(value).__name__ == "Table":
        return True
    return hasattr(value, "__tablename__") or hasattr(value, "__table__")


def _docstrings(tree: ast.Module) -> set[int]:
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in _nodes(tree)
        if isinstance(node, owners) and node.body and isinstance(node.body[0], ast.Expr)
    }


#: Where the bytes of every released migration are recorded.
RELEASED = "tests/architecture/test_released_migrations.py"
_KEY_TARGET = re.compile(r"^(mod_[a-z_]+)\.[a-z_]+\.(?:tenant_id|id)$")
_REFERENCES = re.compile(r"\bREFERENCES\s+(mod_[a-z_]+)\.", re.IGNORECASE)


def _released_bytes(root: Path) -> set[tuple[str, str]]:
    """``(file name, sha256)`` of every migration that shipped in a tag."""
    record = root / RELEASED
    if not record.is_file():
        return set()
    tree = _parsed(record.read_text("utf-8"))
    named = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = set()
    for node in _nodes(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            digest = (
                named.get(value.id)
                if isinstance(value, ast.Name)
                else getattr(value, "value", None)
            )
            name = getattr(key, "value", None)
            if (
                isinstance(name, str)
                and name.endswith(".py")
                and isinstance(digest, str)
            ):
                found.add((name, digest))
    return found


def _prerequisites(source: Path) -> set[str]:
    """The prerequisite names a package gives."""
    return {
        keyword.value.value
        for _path, tree in _trees(source)
        for call in _nodes(tree)
        if isinstance(call, ast.Call) and _call_name(call) == "PrerequisiteSpec"
        for keyword in call.keywords
        if keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
    }


def _says_needed(tree: ast.Module, code: str | None, gives: set[str]) -> bool:
    """The file names the owner's prerequisite, or a field of it says the
    record it points to (``link_outside``)."""
    for node in _nodes(tree):
        if isinstance(node, ast.Constant) and node.value in gives:
            return True
        if (
            isinstance(node, ast.Call)
            and _call_name(node) == "link_outside"
            and node.args
            and getattr(node.args[0], "value", None) == code
        ):
            return True
    return False


#: The kernel's words for a column, or a block of fields, of another module's
#: record: ``(module, kind, ..., prerequisite=)``.
_NAMES_A_RECORD = frozenset({"link_outside", "extends"})
#: What says a kind: its first argument, or ``code=``.
_KIND_CALLS = frozenset({"kind", "declare_kind"})


def record_edges(
    root: Path,
) -> tuple[dict[str, dict[str, set[Path]]], list[tuple[Path, int, str]]]:
    """``package -> {package that declares the record: the files naming it}``,
    and the places that name a record nobody declares.

    A column of another module's record needs that module's definition at the
    start, imported or not, so it is an edge like an import. The module it says
    is the one meant; ``"kernel"`` says only whose the table is, so there the
    package that declares the kind is meant (``party`` is Party's). A record the
    kernel declares itself is no edge."""
    packages = _package_dirs(root)
    sources = {name: folder / "src" / name for name, folder in packages.items()}
    owner_of = {
        code: name for name, source in sources.items() for code in _codes(source)
    }
    owner_of |= {code: n for n, s in sources.items() if (code := _manifest(s)[0])}
    declares: dict[str, str] = {}
    named: list[tuple[str, Path, int, str, str]] = []
    for name, source in sources.items():
        links = _links(source)
        for path, tree in _trees(source):
            for call in _nodes(tree):
                if not isinstance(call, ast.Call):
                    continue
                word = _call_name(call)
                if word in _KIND_CALLS:
                    said = [
                        *call.args[:1],
                        *(k.value for k in call.keywords if k.arg == "code"),
                    ]
                    if said and (code := _said_once(tree, said[0])):
                        declares.setdefault(code, name)
                elif word in _NAMES_A_RECORD and path not in links:
                    module, kind = (
                        [_said_once(tree, a) or "" for a in call.args[:2]] + ["", ""]
                    )[:2]
                    named.append((name, path, call.lineno, module, kind))
    found: dict[str, dict[str, set[Path]]] = {}
    unknown: list[tuple[Path, int, str]] = []
    for name, path, line, module, kind in named:
        if name == KERNEL:
            continue
        owner = declares.get(kind) if module == "kernel" else owner_of.get(module)
        if owner is None:
            unknown.append((path, line, f"{module}.{kind}"))
        elif owner not in (name, KERNEL):
            found.setdefault(name, {}).setdefault(owner, set()).add(path)
    return found, unknown


def _keys(tree: ast.Module) -> dict[int, set[str]]:
    """Node -> the schemas it names only as the target of a foreign key."""
    found: dict[int, set[str]] = {}
    for node in _nodes(tree):
        if isinstance(node, ast.keyword) and node.arg == "referent_schema":
            if isinstance(node.value, ast.Constant):
                found[id(node.value)] = {str(node.value.value)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if target := _KEY_TARGET.match(node.value):
                found[id(node)] = {target[1]}
            elif targets := _REFERENCES.findall(node.value):
                # a schema also named elsewhere in the same text is not covered
                named = re.findall(r"\bmod_[a-z_]+", node.value)
                found[id(node)] = {
                    s for s in targets if named.count(s) == targets.count(s)
                }
    return found


def _file_of(packages: dict[str, Path], dotted: str) -> Path | None:
    top, *rest = dotted.split(".")
    if top not in packages:
        return None
    folder = packages[top] / "src" / top
    for part in rest[:-1]:
        if part not in _names_in(folder):
            return None
        folder = folder / part
    if not rest:
        found = folder / "__init__.py"
        return found if found.is_file() else None
    # by the exact name: a disk that ignores case would take an imported name
    # such as ``Keeping`` for the file ``keeping.py``
    if rest[-1] in _names_in(folder) and (folder / rest[-1] / "__init__.py").is_file():
        return folder / rest[-1] / "__init__.py"
    if f"{rest[-1]}.py" in _names_in(folder):
        return folder / f"{rest[-1]}.py"
    return None


@cache
def _names_in(folder: Path) -> frozenset[str]:
    """The names in a folder, as written; none where it is no folder."""
    return frozenset(os.listdir(folder)) if folder.is_dir() else frozenset()


def _modules_imported(packages: dict[str, Path], tree: ast.Module) -> Iterator[str]:
    """The modules an import statement loads, as the import contracts see them:
    a name that is a file of its own is that module."""
    for how, dotted, names in _imports(tree):
        if how == "import" or (how == "from" and not names):
            yield dotted
        elif how == "from":
            for name in names or ():
                inner = f"{dotted}.{name}"
                yield inner if _file_of(packages, inner) else dotted


def _reaches_flow(packages: dict[str, Path], start: str) -> bool:
    seen = {start}
    todo = [start]
    while todo:
        path = _file_of(packages, todo.pop())
        if path is None:
            continue
        for dotted in _modules_imported(packages, _parsed(path.read_text("utf-8"))):
            if dotted.split(".")[0] == _FLOW:
                return True
            if dotted.startswith("dotmac_") and dotted not in seen:
                seen.add(dotted)
                todo.append(dotted)
    return False


def _layer_index(config: dict) -> dict[str, int]:
    """Module -> the line of the layers list it stands on; 0 is the top."""
    contract = _contract(config, "layers", "Modules import downward only")
    return {
        module.strip(): index
        for index, line in enumerate(contract["layers"])
        for module in line.split("|")
    }


def above_money_flows(config: dict) -> set[str]:
    """Those of the five that the layers of ``config`` hold."""
    return set(MAY_IMPORT_MONEY_FLOWS) & set(_layer_index(config))


def money_gate(config: dict) -> list[str]:
    """The money contract forbids money-flows to every root package but the
    assembly, the flow itself and the five."""
    contract = _contract(config, "forbidden", _MONEY_CONTRACT)
    held = set(contract["source_modules"])
    expected = set(config["root_packages"]) - {"app", _FLOW} - MAY_IMPORT_MONEY_FLOWS
    return [
        f"rule1: {name} may import money flows and is none of the five"
        for name in sorted(expected - held)
    ] + [
        f"rule1: {name} stands in the money contract against the five names"
        for name in sorted(held - expected)
    ]


def link_lines(root: Path) -> tuple[set[str], set[str], set[str]]:
    """``(independence, layers, money flows)``: the lines the import contracts
    need for what link files import of the modules they join."""
    config = _config(root)
    index = _layer_index(config)
    modules = set(index) - FOUNDATIONS
    packages = _package_dirs(root)
    above = above_money_flows(config) if _FLOW in index else set()
    wide = {
        (match[1], match[2])
        for line in _independence(config).get("ignore_imports", [])
        if (match := _EDGE.match(line))
    }
    wide |= {(a, b) for a, held in FLOW_IMPORTS.items() for b in held}
    codes = {m: _manifest(packages[m].joinpath("src", m))[0] for m in modules}
    independence: set[str] = set()
    layers: set[str] = set()
    money: set[str] = set()
    for module in modules:
        source = packages[module] / "src" / module
        for path, (_code, joins) in _links(source).items():
            parts = path.relative_to(source).with_suffix("").parts
            if parts[-1] == "__init__":
                continue
            here = ".".join((module, *parts))
            tree = _parsed(path.read_text("utf-8"))
            for dotted in _modules_imported(packages, tree):
                target = dotted.split(".")[0]
                if target == module or target not in modules:
                    continue
                if codes[target] not in joins:
                    continue
                if (module, target) in wide and dotted == target:
                    continue
                line = f"{here} -> {dotted}"
                independence.add(line)
                if index[target] <= index[module]:
                    layers.add(line)
                if (
                    module != _FLOW
                    and module not in above
                    and target in above
                    and _reaches_flow(packages, dotted)
                ):
                    money.add(line)
    return independence, layers, money


def _block(lines: set[str]) -> str:
    return "".join(f'    "{line}",\n' for line in sorted(lines))


def write_link_lines(root: Path) -> None:
    """Replace every line for one file in the three contracts by the computed
    ones. Lines for a whole package (``.**``) and their comments stay."""
    independence, layers, money = link_lines(root)
    path = root / "pyproject.toml"
    text = path.read_text("utf-8")
    for name, lines in (
        ("Modules are independent of each other", independence),
        ("Modules import downward only", layers),
        (_MONEY_CONTRACT, money),
    ):
        head = text.index(f'name = "{name}"')
        end = text.find("[[tool.importlinter.contracts]]", head)
        end = len(text) if end < 0 else end
        contract = text[head:end]
        if "ignore_imports = [" not in contract:
            contract = contract.replace(
                "forbidden_modules = ",
                "ignore_imports = [\n]\nforbidden_modules = ",
                1,
            )
        start = contract.index("ignore_imports = [") + len("ignore_imports = [")
        stop = contract.index("\n]", start - 1)
        kept = []
        for row in contract[start:stop].split("\n")[1:]:
            said = row.strip()
            if said.startswith(_WRITTEN[:30]) or said.startswith("# Links ("):
                continue
            quoted = re.match(r'"([^"]+)",?$', said)
            if quoted and _LINK_EDGE.match(quoted[1]) and not _EDGE.match(quoted[1]):
                continue
            kept.append(row)
        body = "".join(f"\n{row}" for row in kept)
        body += f"\n    {_WRITTEN}\n{_block(lines)}".rstrip("\n")
        contract = contract[:start] + body + contract[stop:]
        text = text[:head] + contract + text[end:]
    path.write_text(text, "utf-8")


def package_lines(root: Path) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """``(may stand, needed)``: the whole-package edges of the independence
    contract. An edge may stand when a file that is no link file imports it and
    a manifest of the package says it (a library has no code to say, and a
    republished module is the module itself). It is needed of a member, and of a
    flow a member imports, so that no chain runs on through the flow."""
    config = _config(root)
    modules = set(_layers(config)) - FOUNDATIONS
    members = set(_independence(config)["modules"])
    packages = _package_dirs(root)
    sources = {m: packages[m] / "src" / m for m in modules}
    codes = {m: _manifest(sources[m])[0] for m in modules}
    module_of = {code: m for m in modules for code in _codes(sources[m])}
    module_of |= {code: m for m, code in codes.items() if code}
    libraries = {m for m in modules if _is_library(sources[m])}
    held: set[tuple[str, str]] = set()
    for module in modules:
        source = sources[module]
        links = _links(source)
        imported = {
            dotted.split(".")[0]
            for path, tree in _trees(source)
            if path not in links
            for how, dotted, _names in _imports(tree)
            if how != "text"
        }
        said = set(_manifest(source)[2]) | set(_companions(source))
        for beside in _beside_dependencies(source).values():
            said |= beside
        declared = {module_of[code] for code in said if code in module_of}
        declared |= libraries | _republished(source, codes[module])
        held |= {
            (module, target)
            for target in (imported & declared & modules) - {module}
            if (module, target) not in SAME_DISTRIBUTION
        }
    reached = {b for a, b in held if a in members and b in FLOW_IMPORTS}
    return held, {(a, b) for a, b in held if a in members | reached}


def write_package_lines(root: Path) -> None:
    """Make the whole-package lines of the independence contract what the
    manifests say. Lines that stay keep their place and their comments; new ones
    stand above the link lines."""
    held, needed = package_lines(root)
    path = root / "pyproject.toml"
    text = path.read_text("utf-8")
    head = text.index('name = "Modules are independent of each other"')
    end = text.find("[[tool.importlinter.contracts]]", head)
    end = len(text) if end < 0 else end
    contract = text[head:end]
    start = contract.index("ignore_imports = [") + len("ignore_imports = [")
    stop = contract.index("\n]", start - 1)
    kept: list[str] = []
    standing: set[tuple[str, str]] = set()
    for row in contract[start:stop].split("\n")[1:]:
        quoted = re.match(r'"([^"]+)",?$', row.strip())
        if quoted and (edge := _EDGE.match(quoted[1])):
            if (edge[1], edge[2]) not in held:
                continue
            standing.add((edge[1], edge[2]))
        kept.append(row)
    new = [f'    "{a}.** -> {b}",' for a, b in sorted(needed - standing)]
    at = next(
        (i for i, row in enumerate(kept) if row.strip().startswith("# Links (")),
        len(kept),
    )
    kept[at:at] = new
    body = "".join(f"\n{row}" for row in kept)
    contract = contract[:start] + body + contract[stop:]
    path.write_text(text[:head] + contract + text[end:], "utf-8")


_SPI = "Connector plugins depend only on the integration SPI"
_INTEGRATOR = "dotmac_integration"


def connector_detours(root: Path, config: dict) -> list[str]:
    """Rule 6: no connector reaches a module its contract forbids by any road
    that doesn't go through the integrator. The contract judges what a connector
    itself imports; this follows the imports on from there, loading each parent
    package as Python would, and stops at the integrator. A named edge of the
    contract opens its module to that connector alone."""
    contract = next(c for c in config["contracts"] if c["name"] == _SPI)
    forbidden = set(contract["forbidden_modules"])
    named = {
        (match[1], match[2])
        for line in contract.get("ignore_imports", [])
        if (match := _EDGE.match(line))
    }
    packages = {
        path.name: path.parent.parent
        for path in root.glob("packages/*/src/*")
        if path.is_dir()
    }
    found = []
    for connector in sorted(contract["source_modules"]):
        if connector not in packages:
            continue
        source = packages[connector] / "src" / connector
        todo = [(path, (connector,)) for path, _tree in _trees(source)]
        seen = {path for path, _road in todo}
        reached = set()
        while todo:
            path, road = todo.pop()
            tree = _parsed(path.read_text("utf-8"))
            here = road[-1].split(".")[0]
            loaded = [*_modules_imported(packages, tree)]
            loaded += [d for how, d, _names in _imports(tree) if how == "text"]
            for dotted in loaded:
                top = dotted.split(".")[0]
                if top == _INTEGRATOR:
                    continue
                if top in forbidden and top != here and (here, top) not in named:
                    if top not in reached:
                        reached.add(top)
                        found.append(
                            f"rule6: {connector} reaches {top} by "
                            f"{' > '.join((*road, dotted))}"
                        )
                    continue
                parts = dotted.split(".")
                for length in range(1, len(parts) + 1):
                    name = ".".join(parts[:length])
                    file = _file_of(packages, name)
                    if file is not None and file not in seen:
                        seen.add(file)
                        todo.append((file, (*road, name)))
    return found


def module_edge_violations(root: Path) -> list[str]:
    config = _config(root)
    layered = _layers(config)
    modules = set(layered) - FOUNDATIONS
    packages = _package_dirs(root)
    found: list[str] = []

    # Rule 1: the layers list is exactly the guarded packages, once each.
    roots = set(config["root_packages"])
    expected = {
        r
        for r in roots
        if r not in NOT_LAYERED | TOOL_PACKAGES and not r.startswith(CONNECTOR_PREFIX)
    }
    for name in sorted(set(packages) - roots):
        found.append(f"rule1: {name} is outside the import guard")
    connectors = {r for r in roots if r.startswith(CONNECTOR_PREFIX)}
    for name, members, covered in (
        (
            "Connector plugins depend only on the integration SPI",
            "source_modules",
            connectors,
        ),
        ("Connector plugins are independent of each other", "modules", connectors),
        (
            "Tool packages import no module, kernel or assembly",
            "source_modules",
            TOOL_PACKAGES,
        ),
        (
            "Tool packages import no module, kernel or assembly",
            "forbidden_modules",
            set(layered),
        ),
        (
            "Modules and the kernel do not import tool packages",
            "source_modules",
            set(layered) - {"dotmac_ui"},
        ),
        (
            "Modules and the kernel do not import tool packages",
            "forbidden_modules",
            TOOL_PACKAGES,
        ),
        (
            "Connector plugins depend only on the integration SPI",
            "forbidden_modules",
            set(layered) - {"dotmac_integration"},
        ),
    ):
        contract = next(c for c in config["contracts"] if c["name"] == name)
        for missing in sorted(covered - set(contract[members])):
            found.append(f"rule1: {name!r} {members} omits {missing}")
    for name in sorted({m for m in layered if layered.count(m) > 1}):
        found.append(f"rule1: {name} appears twice in the layers")
    for name in sorted(set(layered) ^ expected):
        found.append(f"rule1: {name} is not in both the layers and the root packages")
    seconds = {second for _, second in SAME_DISTRIBUTION}
    independent = modules - set(FLOW_IMPORTS) - seconds
    for name in sorted(set(_independence(config)["modules"]) ^ independent):
        found.append(f"rule1: {name} is not in both the layers and independence")
    layers_contract = _contract(config, "layers", "Modules import downward only")
    codes = {m: _manifest(packages[m].joinpath("src", m))[0] for m in modules}

    def _a_links_own(line: str) -> bool:
        match = _LINK_EDGE.match(line)
        if not match or not {match[1], match[3]} <= modules:
            return False
        source = packages[match[1]] / "src" / match[1]
        path = source.joinpath(*match[2].split(".")).with_suffix(".py")
        link = _links(source).get(path)
        return link is not None and codes[match[3]] in link[1]

    exceptions = layers_contract.get("ignore_imports", [])
    if set(layers_contract) - {"ignore_imports"} != {
        "name",
        "id",
        "type",
        "layers",
    } or not all(map(_a_links_own, exceptions)):
        found.append("rule1: the layers contract takes no exceptions but a link's")

    independence, downward, money = link_lines(root)
    money_contract = next(
        (c for c in config["contracts"] if c["name"] == _MONEY_CONTRACT), {}
    )
    for label, needed, held in (
        ("independence", independence, _independence(config)),
        ("layers", downward, layers_contract),
        ("money flows", money, money_contract),
    ):
        for line in sorted(needed - set(held.get("ignore_imports", []))):
            found.append(f"rule1: the {label} contract misses a link line: {line!r}")
    found += connector_detours(root, config)
    found += money_gate(config)
    for line in sorted(set(money_contract.get("ignore_imports", [])) - money):
        found.append(f"rule1: {line!r} is no link's line past money flows")

    named: dict[str, set[str]] = {m: set() for m in modules}
    for line in _independence(config).get("ignore_imports", []):
        if _a_links_own(line):
            continue
        match = _EDGE.match(line)
        if not match or not {match[1], match[2]} <= modules:
            found.append(f"rule1: {line!r} does not name one module-to-module edge")
            continue
        named[match[1]].add(match[2])

    manifests = {m: _manifest(packages[m].joinpath("src", m)) for m in modules}
    code_of = {m: manifests[m][0] for m in modules}
    module_of = {code: m for m in modules for code in _codes(packages[m] / "src" / m)}
    module_of |= {code: m for m, code in code_of.items() if code}
    schema_owner = {
        f"mod_{short}": m for m, (_, short, _deps) in manifests.items() if short
    }

    shipped = _released_bytes(root)
    libraries = {m for m in modules if _is_library(packages[m] / "src" / m)}
    gives = {m: _prerequisites(packages[m] / "src" / m) for m in modules}
    records, unknown = record_edges(root)
    height = _layer_index(config)
    for path, line, said in sorted(unknown):
        where = path.relative_to(root / "packages")
        found.append(f"rule2: {where}:{line} names {said}, a record nobody declares")

    for module in sorted(modules):
        package = packages[module]
        source = package / "src" / module
        imported: set[str] = set()
        importing: dict[str, set[Path]] = {}
        links = _links(source)
        for path, tree in _trees(source):
            where = f"{module}/{path.relative_to(source)}"
            for how, dotted, names in () if path in links else _imports(tree):
                target = dotted.split(".")[0]
                if not target.startswith("dotmac_") or target == module:
                    continue
                if target in FOUNDATIONS or (module, target) in SAME_DISTRIBUTION:
                    continue
                imported.add(target)
                importing.setdefault(target, set()).add(path)
                # Rule 4: only ``from dotmac_x import name``.
                if how != "from":
                    found.append(f"rule4: {where} imports {dotted} by {how}")
                    continue
                # Rule 3: public names of the front door, never a table class.
                if dotted != target:
                    found.append(f"rule3: {where} reaches inside {dotted}")
                    continue
                lower = importlib.import_module(target)
                public = set(getattr(lower, "__all__", ()))
                for name in names or ():
                    if name not in public:
                        found.append(f"rule3: {where} imports non-public {name}")
                    elif _is_table_bearing(getattr(lower, name)):
                        found.append(f"rule3: {where} imports table {target}.{name}")
            # Rule 5: nobody touches another module's schema. A released step
            # is history, judged by the rule of its own day.
            if (path.name, hashlib.sha256(path.read_bytes()).hexdigest()) in shipped:
                continue
            docstrings = _docstrings(tree)
            keys = _keys(tree)
            for node in _nodes(tree):
                if (
                    isinstance(node, ast.Call)
                    and _call_name(node) == "module_schema"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                ):
                    owner = schema_owner.get(f"mod_{node.args[0].value}", module)
                    if owner != module:
                        found.append(f"rule5: {where} takes the schema of {owner}")
                elif (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docstrings
                ):
                    for schema in re.findall(r"\bmod_[a-z_]+", node.value):
                        owner = schema_owner.get(schema, module)
                        if owner == module or (
                            # a key, in a file that says it needs the owner
                            schema in keys.get(id(node), ())
                            and _says_needed(tree, code_of.get(owner), gives[owner])
                        ):
                            continue
                        found.append(f"rule5: {where} names {schema} of {owner}")

        # Rule 2: named edges, requirements, release allowlist and manifest.
        edges = set(FLOW_IMPORTS.get(module, named[module]))
        if imported != edges:
            found.append(
                f"rule2: {module} imports {sorted(imported)} but names {sorted(edges)}"
            )
        # A column naming another module's record is an edge of its own: it has
        # no import line, and everything else an import has. What only a
        # companion's files name is that companion's.
        own_needs = _own_dependencies(source)
        by_record = {
            target
            for target, files in records.get(module, {}).items()
            if (theirs := {c for c, m in module_of.items() if m == target}) & own_needs
            or uncovered(source, theirs, files)
        }
        for target in sorted(by_record - edges):
            if height.get(target, -1) <= height[module]:
                found.append(
                    f"rule1: {module} names a record of {target}, "
                    "which doesn't stand below it"
                )
        edges |= by_record
        requirements = {
            r
            for r in _declared_requirements(package)
            if r not in FOUNDATIONS and (module, r) not in SAME_DISTRIBUTION
        }
        # A distribution's extras are named after the links of any package in it:
        # its second package releases the same requirements.
        linked = (
            codes
            for name, held in packages.items()
            if held == package
            for codes in named_links(held / "src" / name).values()
        )
        pairs = _pair_requirements(package, set().union(*linked))
        requirements -= pairs - edges
        if requirements != edges:
            found.append(
                f"rule2: {module} requires {sorted(requirements)}, "
                f"edges are {sorted(edges)}"
            )
        released = _released_requirements(root, package)
        if released is None:
            if edges:
                found.append(f"rule2: {module} has edges but no release entry")
        elif released - FOUNDATIONS != edges | pairs:
            found.append(
                f"rule2: {module} releases with {sorted(released - FOUNDATIONS)}, "
                f"edges are {sorted(edges)}"
            )
        declared = {
            module_of.get(code, f"code:{code}") for code in manifests[module][2]
        }
        undeclared, unimported = MANIFEST_DRIFT.get(module, (frozenset(), frozenset()))
        own = _republished(source, code_of[module])
        if code_of[module] is not None:
            for codes in _beside_dependencies(source).values():
                declared |= {module_of.get(c, f"code:{c}") for c in codes}
            said: dict[str, set[str]] = {}
            for code in _companions(source):
                said.setdefault(module_of.get(code, f"code:{code}"), set()).add(code)
            for target, codes in sorted(said.items()):
                if target == module or target not in importing:
                    continue
                declared.add(target)
                outside = uncovered(source, codes, importing[target])
                if outside:
                    names = ", ".join(str(p.relative_to(source)) for p in outside)
                    found.append(
                        f"rule2: {module} declares {target} only for a companion "
                        f"but {names} imports it"
                    )
        declared |= {module_of[c] for c in own_needs if module_of.get(c) in by_record}
        declared.discard(module)
        if (edges - own - declared - libraries, declared - edges) != (
            undeclared,
            unimported,
        ):
            found.append(
                f"rule2: {module} manifest declares {sorted(declared)}, "
                f"edges are {sorted(edges)}"
            )

    # The kernel imports no module, by any spelling.
    for path, tree in _trees(root / "packages/dotmac-kernel/src" / KERNEL):
        for _how, dotted, _names in _imports(tree):
            if dotted.split(".")[0] in modules:
                found.append(f"kernel: {path.name} imports {dotted}")
    return found


def _codes(source: Path) -> set[str]:
    """Every module code a package declares (some publish two)."""
    return {
        code
        for _path, tree in _trees(source)
        for call in _nodes(tree)
        if (
            isinstance(call, ast.Call)
            and _call_name(call) in _BUILDERS
            and not _joins(call)
        )
        for keyword in call.keywords
        if keyword.arg == "code"
        and (code := _said_once(tree, keyword.value)) is not None
    }


def _is_library(source: Path) -> bool:
    """A package that declares no manifest at all: it has no module code to
    name, so an edge to it is held by requirement and release entry only. A
    connector is never one: a module takes it through the integrator."""
    if source.name.startswith("dotmac_connector_"):
        return False
    return not (source / "manifest.py").is_file() and not any(
        isinstance(call, ast.Call) and _call_name(call) in _MANIFEST_CALLS
        for _path, tree in _trees(source)
        for call in _nodes(tree)
    )


def undeclared_imports(root: Path) -> list[tuple[str, str]]:
    """``(module, imported module)`` by code, where a file imports it and no
    manifest of the package covering that file says so."""
    layered = set(_layers(_config(root))) - FOUNDATIONS
    packages = _package_dirs(root)
    out: set[tuple[str, str]] = set()
    for module in layered:
        source = packages[module] / "src" / module
        code = _manifest(source)[0]
        if code is None:
            continue
        importing: dict[str, set[Path]] = {}
        links = _links(source)
        for path, tree in _trees(source):
            for _how, dotted, _names in () if path in links else _imports(tree):
                target = dotted.split(".")[0]
                if target == module or target not in layered:
                    continue
                if (module, target) not in SAME_DISTRIBUTION:
                    importing.setdefault(target, set()).add(path)
        for target, files in importing.items():
            other = _manifest(packages[target] / "src" / target)[0]
            codes = _codes(packages[target] / "src" / target)
            if other and uncovered(source, {other, *codes}, files):
                out.add((code, other))
    return sorted(out)


_LISTS = re.compile(r"^(.*?)(\[[^\]]*\])(.*?)(\[[^\]]*\])(.*)$")


def pieces(finding: str) -> list[tuple[str, ...]]:
    """One finding as what can be repaired one at a time: of a message that
    compares two lists, each name in one and not the other."""
    match = _LISTS.match(finding)
    if not match:
        return [(finding,)]
    head, first, middle, second, tail = match.groups()
    one, two = set(ast.literal_eval(first)), set(ast.literal_eval(second))
    said = f"{head}{middle}{tail}"
    return [(said, "first only", name) for name in sorted(one - two)] + [
        (said, "second only", name) for name in sorted(two - one)
    ]


def _said_per_line(root: Path, piece: tuple[str, ...]) -> bool:
    """A manifest that doesn't declare an imported module: the import rule
    names each such line."""
    if len(piece) != 3 or "manifest declares" not in piece[0]:
        return False
    module = piece[0].split()[1]
    return piece[1] == "second only" and (module, piece[2]) in _per_line(root)


@cache
def _per_line(root: Path) -> set[tuple[str, str]]:
    from scripts.import_rule import breaches, declared_modules

    found, _ = breaches(root, declared_modules(root))
    return {(b.owner, b.imports) for b in found}


def all_pieces(root: Path) -> Counter:
    return Counter(
        piece for finding in module_edge_violations(root) for piece in pieces(finding)
    )


_STEP = re.compile(r"^rule\d: (dotmac_[a-z_]+/migrations/\S+\.py) ")


def joined_steps(root: Path, rev: str) -> set[str]:
    """``module/path`` of the migration files that stand now as at ``rev``."""

    def git(*args: str) -> set[str]:
        out = subprocess.run(
            ["git", "-C", str(root), *args, "--", "packages"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return set(out.splitlines())

    unchanged = git("ls-tree", "-r", "--name-only", rev)
    unchanged -= git("diff", "--name-only", "--no-renames", "--relative", rev)
    return {
        "/".join(parts[3:])
        for parts in (name.split("/") for name in unchanged)
        if parts[2:3] == ["src"] and parts[4:5] == ["migrations"]
    }


def in_joined_steps(found: Counter, joined: set[str]) -> Counter:
    """The findings that stand in one of those files."""
    return Counter(
        {
            piece: count
            for piece, count in found.items()
            if (step := _STEP.match(piece[0])) and step[1] in joined
        }
    )


class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """A stand-in for a compiled part that is not built here, and a note of
    which were used."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def find_spec(self, name: str, path=None, target=None):
        if name.startswith("dotmac_") and name.endswith("._native"):
            folder = name.split(".")[0]
            if not any(
                next(Path(entry, folder).glob("_native*.so"), None)
                for entry in sys.path
                if entry
            ):
                return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec):
        from unittest.mock import MagicMock

        self.used.add(spec.name)
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module) -> None:
        pass


def _stands(text: str) -> Counter:
    """The findings of the line ``--pieces`` prints."""
    for line in reversed(text.splitlines()):
        if line.startswith('{"stands":'):
            return Counter(
                {tuple(piece): number for piece, number in json.loads(line)["stands"]}
            )
    raise ValueError("no answer about what stands in the tree")


def say_pieces(root: Path) -> int:
    """What stands in ``root``, whose packages are the ones on the path."""
    native = _Native()
    sys.meta_path.insert(0, native)
    found = all_pieces(root)
    # A module from elsewhere would be another tree's public names.
    elsewhere = sorted(
        name
        for name, module in list(sys.modules.items())
        if name.startswith("dotmac_")
        and getattr(module, "__file__", None)
        and not Path(module.__file__).resolve().is_relative_to(root)
    )
    if elsewhere:
        print(f"not from {root}: {', '.join(elsewhere[:8])}", file=sys.stderr)
        return 2
    said = [[list(piece), number] for piece, number in sorted(found.items())]
    print(json.dumps({"stands": said, "stood_in": sorted(native.used)}))
    return 0


def pieces_of(root: Path) -> Counter:
    """``all_pieces`` of another tree, in a process that has only its packages."""
    path = [root, *sorted(root.glob("packages/*/src"))]
    me = str(Path(__file__).resolve())
    done = subprocess.run(
        [sys.executable, "-P", "-B", me, "--pieces", str(root)],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, path))},
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise subprocess.CalledProcessError(
            done.returncode, done.args, done.stdout, done.stderr
        )
    return _stands(done.stdout)


def at_revision(root: Path, rev: str) -> Counter:
    packed = subprocess.run(
        [
            *("git", "-C", str(root), "archive", "--format=tar", rev, "--"),
            *("packages", "pyproject.toml", ".github/release-modules.json"),
            RELEASED,
        ],
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
            # every file: the base's modules are imported, not only read
            tar.extractall(folder, filter="data")
        return pieces_of(Path(folder).resolve())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="The module edge rule.")
    parser.add_argument("--base", help="fail only on what this revision hadn't")
    parser.add_argument(
        "--joined", help="say apart what stands in migration files joined by then"
    )
    parser.add_argument(
        "--write", action="store_true", help="write the lines of the contracts"
    )
    parser.add_argument("--pieces", action="store_true", help="print what stands")
    parser.add_argument("--before", type=Path, help="a kept answer of --pieces")
    parser.add_argument("root", nargs="?", type=Path, help="only with --pieces")
    said = parser.parse_args(argv[1:])
    if said.write:
        # the link lines are computed beside the whole lines, so those first
        write_package_lines(ROOT)
        write_link_lines(ROOT)
        return 0
    if said.pieces:
        return say_pieces((said.root or ROOT).resolve())
    if said.root:
        parser.error("another tree is judged with --pieces and its own packages")
    found = all_pieces(ROOT)
    new, total = found, ""
    if said.base or said.before:
        try:
            if said.before:
                before = _stands(said.before.read_text(encoding="utf-8"))
            else:
                before = at_revision(ROOT, said.base)
        except subprocess.CalledProcessError as error:
            why = (error.stderr or b"")[-300:]
            why = why.decode() if isinstance(why, bytes) else why
            print(f"the base {said.base!r} can't be judged: {why.strip()}")
            return 2
        except (OSError, ValueError, tarfile.TarError):
            print(f"the base {said.base or said.before!r} can't be read")
            return 2
        new = found - before
        total = f"; at the base {sum(before.values())}"
    failing = [p for p in sorted(new.elements()) if not _said_per_line(ROOT, p)]
    apart: Counter = Counter()
    if rev := said.joined or said.base:
        try:
            apart = in_joined_steps(found, joined_steps(ROOT, rev))
        except (OSError, subprocess.CalledProcessError):
            print(f"the revision {rev!r} can't be read")
            return 2
    for piece in failing:
        if piece not in apart:
            print(" | ".join(piece))
    if apart:
        steps = Counter(_STEP.match(p[0])[1] for p in apart.elements())
        names = ", ".join(f"{step} ({n})" for step, n in sorted(steps.items()))
        print(f"{sum(apart.values())} in joined, unreleased steps: {names}")
    print(f"{sum(found.values())} findings{total}; {len(failing)} shown as failing")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main(sys.argv))
