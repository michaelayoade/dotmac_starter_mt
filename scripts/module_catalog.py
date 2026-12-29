#!/usr/bin/env python3
"""Generate the human module catalogue from the facts that already own it.

This script deliberately owns no module metadata.  It joins:

* ``packages/*/EXTRACTION.toml`` for contract, evidence and adoption state;
* package ``pyproject.toml`` for declared version and kernel requirement;
* ``ModuleManifest`` source for persistence-plane and schema declarations; and
* the three closed release allowlists for publication policy.

Stdlib only so the catalogue can be checked before repository dependencies are
installed, just like the module release resolver.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT: Final = REPO_ROOT / "docs" / "MODULE_CATALOG.md"
ALLOWLIST_PATH: Final = REPO_ROOT / ".github" / "release-modules.json"

CLASSIFICATION_LABELS: Final = {
    "universal-facility": "universal facility",
    "presentation-foundation": "presentation foundation",
    "optional-module": "optional module",
    # A distribution a product CALLS rather than installs: an external protocol
    # and no rows. It has no manifest, so the "optional module has no
    # manifest.py" rule below must not reach it — the catalogue renders `n/a`
    # for its persistence plane, which is the truth rather than a gap
    # (ADR-0006, 2026-08-14 amendment).
    "stateless-protocol-adapter": "stateless protocol adapter",
    # Data, not an adapter. A catalogue holds one owner's canonical capability
    # schema bytes and their digests; it calls nothing, so where an adapter is
    # ALLOWED to reach a provider (httpx and friends) a catalogue is REFUSED
    # one. That is the property the separate word buys, and it is what the
    # contract release lane enforces (ADR-0006, 2026-08-26 amendment).
    "stateless-contract-catalogue": "stateless contract catalogue",
    # An adapter whose provider interface is a database the PROVIDER owns
    # (the FreeRADIUS SQL schema). It is called, not installed, exactly like
    # the protocol adapter above, so the catalogue renders `n/a` for its
    # persistence plane too — the rows it writes are the provider's, in the
    # provider's schema, and a lineage tool (`alembic`) stays refused
    # because that would mean owning the schema (ADR-0074).
    "stateless-sql-adapter": "stateless SQL adapter",
}
DEDICATED_RELEASE_WORKFLOWS: Final = {
    "dotmac-kernel": ".github/workflows/release-kernel.yml",
    "dotmac-ui": ".github/workflows/release-ui.yml",
}


class CatalogError(RuntimeError):
    """The source metadata cannot produce one unambiguous catalogue row."""


@dataclass(frozen=True)
class ModuleRecord:
    distribution: str
    version: str
    classification: str
    evidence_status: str
    source_mode: str
    owner: str
    contract: str
    contract_consumers: tuple[str, ...]
    candidate_consumers: tuple[str, ...]
    package_dir: Path
    dossier_path: Path
    manifest_path: Path | None
    persistence_plane: str
    installation_sets: tuple[str, ...]
    db_schema: str | None
    kernel_requirement: str | None
    release_policy: str
    release_path: Path | None


def _load_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _load_allowlist(repo_root: Path) -> dict[str, dict]:
    path = repo_root / ".github" / "release-modules.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    modules = data.get("modules")
    if not isinstance(modules, dict):
        raise CatalogError(f"{path}: modules must be an object")
    return modules


def _load_adapter_allowlist(repo_root: Path) -> dict[str, dict]:
    """The stateless-protocol-adapter lane (ADR-0006, 2026-08-14 amendment).

    A SECOND closed allowlist, because an adapter has no `db_schema`,
    `manifest_attr` or `kernel_floor` for the module lane to assert. The
    catalogue reads it for one reason: without it, the first adapter to be
    listed would still be rendered "not allowlisted" here — a generated document
    quietly contradicting the file that governs it.
    """
    path = repo_root / ".github" / "release-adapters.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    adapters = data.get("adapters")
    if not isinstance(adapters, dict):
        raise CatalogError(f"{path}: adapters must be an object")
    return adapters


def _load_contract_allowlist(repo_root: Path) -> dict[str, dict]:
    """The stateless-contract-catalogue lane (ADR-0006, 2026-08-26 amendment).

    A FOURTH closed allowlist. It exists for the property the adapter lane
    cannot assert: a catalogue reaches no provider at all, so the lane refuses
    the network imports an adapter is allowed to make. Read here for the same
    reason as the adapter lane — so the generated document cannot call an
    allowlisted package "not allowlisted".
    """
    path = repo_root / ".github" / "release-contracts.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    contracts = data.get("contracts")
    if not isinstance(contracts, dict):
        raise CatalogError(f"{path}: contracts must be an object")
    return contracts


def _load_connector_allowlist(repo_root: Path) -> dict[str, dict]:
    """The discovered connector-plugin lane (ADR-0024)."""
    path = repo_root / ".github" / "release-connectors.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    connectors = data.get("connectors")
    if not isinstance(connectors, dict):
        raise CatalogError(f"{path}: connectors must be an object")
    return connectors


def _shared_package_dirs(repo_root: Path) -> list[Path]:
    packages = repo_root / "packages"
    return sorted(
        path
        for path in packages.iterdir()
        if path.is_dir() and (path / "pyproject.toml").is_file()
    )


def _module_manifest_path(package_dir: Path) -> Path | None:
    manifests = sorted((package_dir / "src").glob("*/manifest.py"))
    if len(manifests) > 1:
        listed = ", ".join(str(path) for path in manifests)
        raise CatalogError(f"{package_dir.name}: multiple module manifests: {listed}")
    return manifests[0] if manifests else None


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _named_words(node: ast.expr) -> list[ast.keyword]:
    """The keywords a ``{"code": ...}`` or ``dict(code=...)`` holds."""
    if isinstance(node, ast.Call) and _call_name(node.func) == "dict":
        return [item for item in node.keywords if item.arg is not None]
    if not isinstance(node, ast.Dict):
        return []
    return [
        ast.keyword(arg=key.value, value=item)
        for key, item in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    ]


def _within(path: Path, statement: ast.ImportFrom) -> Path | None:
    """The file of this package an import names; None for anything outside."""
    if path.parent.name.startswith("dotmac_"):
        package = next(p for p in path.parents if p.parent.name == "src")
    else:
        package = path.parent
    parts = statement.module.split(".") if statement.module else []
    if statement.level:
        start = path.parents[statement.level - 1]
    elif parts and parts[0] == package.name:
        start = package.parent
    else:
        return None
    target = start.joinpath(*parts)
    for found in (target.with_suffix(".py"), target / "__init__.py"):
        if found.is_file():
            return found
    return None


def _expanded(
    call: ast.Call,
    declared: dict[str, ast.Call],
    words: dict[str, list[ast.keyword]],
) -> ast.Call:
    """``call`` with each ``**DECLARED`` and ``**{...}`` written out."""

    def spread(said: ast.expr) -> list[ast.keyword] | None:
        if isinstance(said, ast.Name):
            return words.get(said.id)
        if isinstance(said, ast.Dict):
            given: list[ast.keyword] = []
            for key, item in zip(said.keys, said.values, strict=True):
                if key is None:
                    given.extend(spread(item) or [])
                elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                    given.append(ast.keyword(arg=key.value, value=item))
            return given
        # ``{f.name: getattr(x, f.name) for f in fields(x)}``: all that x says
        if isinstance(said, ast.DictComp):
            over = said.generators[0].iter
            if isinstance(over, ast.Call) and _call_name(over.func) == "fields":
                of = over.args[0]
                if isinstance(of, ast.Name) and of.id in declared:
                    return declared[of.id].keywords
        return None

    given: list[ast.keyword] = []
    for keyword in call.keywords:
        written = spread(keyword.value) if keyword.arg is None else None
        given.extend([keyword] if written is None else written)
    return ast.Call(func=call.func, args=call.args, keywords=given)


def _as_declared(
    call: ast.Call,
    declared: dict[str, ast.Call],
    words: dict[str, list[ast.keyword]],
) -> ast.Call:
    """``replace(x, ...)`` is what ``x`` was at that line, with the later words
    winning. So a name given again keeps its earlier declaration."""
    call = _expanded(call, declared, words)
    if _call_name(call.func) != "replace" or not call.args:
        return call
    base = call.args[0]
    if not isinstance(base, ast.Name) or base.id not in declared:
        return call
    earlier = declared[base.id]
    return ast.Call(
        func=earlier.func,
        args=earlier.args,
        keywords=[*earlier.keywords, *call.keywords],
    )


Declarations = tuple[dict[str, ast.Call], dict[str, list[ast.keyword]], ast.Module]


def _declarations(path: Path, read: dict[Path, Declarations]) -> Declarations:
    """The calls a file gives names to, its own and those it imports from a
    file of the same package; and its ``{"code": ...}`` words."""
    if path in read:
        return read[path]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    declared: dict[str, ast.Call] = {}
    words: dict[str, list[ast.keyword]] = {}  # ``DECLARED``, given as ``**``
    read[path] = declared, words, tree  # held first: two files may import round
    for statement in tree.body:
        value: ast.expr | None = None
        targets: list[ast.expr] = []
        if isinstance(statement, ast.ImportFrom):
            source = _within(path, statement)
            if source is not None:
                theirs, their_words, _ = _declarations(source, read)
                for alias in statement.names:
                    name = alias.asname or alias.name
                    if alias.name in theirs:
                        declared[name] = theirs[alias.name]
                    if alias.name in their_words:
                        words[name] = their_words[alias.name]
        elif isinstance(statement, ast.Assign):
            value = statement.value
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign):
            value = statement.value
            targets = [statement.target]
        if value is not None and (named := _named_words(value)):
            words.update({t.id: named for t in targets if isinstance(t, ast.Name)})
        if not isinstance(value, ast.Call):
            continue
        call = _as_declared(value, declared, words)
        for target in targets:
            if isinstance(target, ast.Name):
                declared[target.id] = call
    return declared, words, tree


def _module_manifest_call(path: Path) -> ast.Call:
    """The call that builds the module, read and never imported: ``module =``
    a manifest, ``replace`` of one declared above or in a file of the same
    package, or else the one a ``*_module`` function returns."""
    declared, words, tree = _declarations(path, {})
    value = declared.get("module")
    if value is None:
        built = [
            found.value
            for function in tree.body
            if isinstance(function, ast.FunctionDef)
            and function.name.endswith("_module")
            for found in ast.walk(function)
            if isinstance(found, ast.Return) and isinstance(found.value, ast.Call)
        ]
        if len(built) != 1:
            raise CatalogError(f"{path}: no module = ModuleManifest(...) declaration")
        value = _as_declared(built[0], declared, words)
    # `module_manifest` takes the same keywords
    if _call_name(value.func) not in ("ModuleManifest", "module_manifest"):
        raise CatalogError(f"{path}: module is not constructed with ModuleManifest")
    return value


def _keyword_map(call: ast.Call) -> dict[str, ast.expr]:
    return {
        keyword.arg: keyword.value
        for keyword in call.keywords
        if keyword.arg is not None
    }


def _literal_string(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Constant) and node.value is None:
        return None
    return None


def _declares_values(node: ast.expr | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Constant):
        return node.value is not None and bool(node.value)
    if isinstance(node, ast.List | ast.Set | ast.Tuple):
        return bool(node.elts)
    # A named tuple such as TENANT_TABLES is a real declaration. The live
    # manifest and namespace gates validate its members; this catalogue only
    # classifies which plane the manifest declares.
    return True


def _plane_name(node: ast.expr) -> str | None:
    """`ModulePlane.TENANT` -> "tenant". Only the declared enum form counts."""
    if isinstance(node, ast.Attribute) and _call_name(node.value) == "ModulePlane":
        return node.attr.lower()
    return None


def _installation_sets(
    keywords: dict[str, ast.expr], capability: str
) -> tuple[str, ...]:
    """ADR-0028 § 1: what this ONE lineage can be asked to build.

    An empty or absent declaration is not "nothing" — it is the historical
    ATOMIC contract, where every declared plane installs together. Rendering
    that as a blank cell would invite exactly the omission-reads-as-intent
    confusion ADR-0028 § 2 exists to remove.
    """
    node = keywords.get("supported_plane_sets")
    if node is None or not isinstance(node, ast.Tuple | ast.List) or not node.elts:
        return ("atomic",) if capability != "stateless" else ()
    sets: list[str] = []
    for element in node.elts:
        if not isinstance(element, ast.Tuple | ast.List):
            raise CatalogError("supported_plane_sets entries must be literal tuples")
        planes = [_plane_name(item) for item in element.elts]
        if any(plane is None for plane in planes):
            raise CatalogError("supported_plane_sets must use ModulePlane members")
        sets.append("+".join(sorted(plane for plane in planes if plane)))
    return tuple(dict.fromkeys(sets))


def _persistence_from_manifest(
    path: Path,
) -> tuple[str, tuple[str, ...], str | None]:
    """Capability, buildable installation sets, schema — three separate facts.

    ADR-0028 § 1 keeps these apart deliberately. Capability is what the module
    OWNS tables for; the installation sets are what its one lineage can be asked
    to BUILD. Collapsing them is the mistake ADR-0028 supersedes ADR-0027 to fix.
    """
    call = _module_manifest_call(path)
    keywords = _keyword_map(call)
    short_code = _literal_string(keywords.get("short_code"))
    tenant = _declares_values(keywords.get("tables"))
    platform = _declares_values(keywords.get("platform_tables"))
    # `module_manifest` adds the tables of the records it is handed
    if call.args and short_code is not None and "tables" not in keywords:
        tenant = True

    if (tenant or platform) and short_code is None:
        raise CatalogError(f"{path}: declares tables without a literal short_code")
    if short_code is not None and not (tenant or platform):
        raise CatalogError(f"{path}: stateful manifest declares no persistence plane")
    if tenant and platform:
        capability = "tenant+platform"
    elif tenant:
        capability = "tenant"
    elif platform:
        capability = "platform"
    else:
        capability = "stateless"

    sets = _installation_sets(keywords, capability)
    for entry in sets:
        if entry == "atomic":
            continue
        for plane in entry.split("+"):
            if plane not in capability.split("+"):
                raise CatalogError(
                    f"{path}: supported_plane_sets names {plane!r}, which the "
                    f"manifest owns no tables for (capability {capability!r})"
                )

    schema = f"mod_{short_code}" if capability != "stateless" else None
    return capability, sets, schema


def assembly_installed(repo_root: Path = REPO_ROOT) -> frozenset[str]:
    """Which modules this assembly composes at all.

    Needed to keep the selection column honest: a module the assembly does not
    install owes it no plane selection, and flagging one would make the
    catalogue cry wolf on every distribution the product simply does not use.
    """
    source = repo_root / "app" / "assembly.py"
    if not source.exists():
        return frozenset()
    tree = ast.parse(source.read_text(encoding="utf-8"))
    installed: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "module"
            and isinstance(node.value, ast.Name)
            and node.value.id.startswith("dotmac_")
        ):
            installed.add(node.value.id.removeprefix("dotmac_"))
    return frozenset(installed)


def assembly_selections(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    """What THIS assembly installs, per ADR-0028 § 2.

    Read from `app/assembly.py`'s `module_planes`, because the assembly — not
    the manifest — is where installation intent lives. A selectable module
    absent from this mapping is an invalid assembly, so a blank cell here is a
    finding rather than a default.
    """
    source = repo_root / "app" / "assembly.py"
    if not source.exists():
        return {}
    tree = ast.parse(source.read_text(encoding="utf-8"))
    selections: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _call_name(node.func) != "ModulePlaneSelection":
            continue
        keywords = _keyword_map(node)
        module = _literal_string(keywords.get("module"))
        planes_node = keywords.get("planes")
        if module is None or not isinstance(planes_node, ast.Tuple | ast.List):
            raise CatalogError("assembly.py: ModulePlaneSelection must use literals")
        planes = [_plane_name(item) for item in planes_node.elts]
        if not planes or any(plane is None for plane in planes):
            raise CatalogError(
                f"assembly.py: selection for {module!r} must name ModulePlane members"
            )
        selections[module] = "+".join(sorted(plane for plane in planes if plane))
    return selections


def _kernel_requirement(dependencies: dict) -> str | None:
    dependency = dependencies.get("dotmac-kernel")
    if isinstance(dependency, str):
        return dependency
    if isinstance(dependency, dict):
        version = dependency.get("version")
        if isinstance(version, str):
            return version
        path = dependency.get("path")
        if isinstance(path, str):
            return f"path:{path}"
    return None


def _string_tuple(value: object, *, field: str, package: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CatalogError(f"{package}: {field} must be a string list")
    return tuple(sorted(set(value)))


def discover_modules(repo_root: Path = REPO_ROOT) -> tuple[ModuleRecord, ...]:
    allowlist = _load_allowlist(repo_root)
    adapter_allowlist = _load_adapter_allowlist(repo_root)
    connector_allowlist = _load_connector_allowlist(repo_root)
    contract_allowlist = _load_contract_allowlist(repo_root)
    records: list[ModuleRecord] = []

    for package_dir in _shared_package_dirs(repo_root):
        pyproject_path = package_dir / "pyproject.toml"
        dossier_path = package_dir / "EXTRACTION.toml"
        if not dossier_path.is_file():
            raise CatalogError(f"{package_dir.name}: missing EXTRACTION.toml")

        poetry = _load_toml(pyproject_path)["tool"]["poetry"]
        dossier = _load_toml(dossier_path)
        distribution = poetry["name"]
        if distribution != package_dir.name or dossier.get("package") != distribution:
            raise CatalogError(
                f"{package_dir.name}: directory, pyproject name and dossier "
                "package disagree"
            )

        classification = dossier.get("classification")
        if classification not in CLASSIFICATION_LABELS:
            raise CatalogError(
                f"{distribution}: unknown classification {classification!r}"
            )

        manifest_path = _module_manifest_path(package_dir)
        if classification == "optional-module" and manifest_path is None:
            raise CatalogError(f"{distribution}: optional module has no manifest.py")
        if manifest_path is None:
            persistence_plane, installation_sets, db_schema = "n/a", (), None
        else:
            persistence_plane, installation_sets, db_schema = (
                _persistence_from_manifest(manifest_path)
            )

        release_entry = allowlist.get(distribution)
        if release_entry is not None:
            expected_dir = package_dir.relative_to(repo_root).as_posix()
            if release_entry.get("package_dir") != expected_dir:
                raise CatalogError(
                    f"{distribution}: release package_dir disagrees with {expected_dir}"
                )
            allowlisted_schema = release_entry.get("db_schema")
            if allowlisted_schema != db_schema:
                raise CatalogError(
                    f"{distribution}: manifest schema {db_schema!r} disagrees with "
                    f"release allowlist {allowlisted_schema!r}"
                )
            release_policy = "module allowlist"
            release_path = repo_root / ".github" / "release-modules.json"
        elif distribution in adapter_allowlist:
            # The stateless lane. No schema to cross-check against a manifest —
            # there is no manifest — so the only assertion available here is
            # that the entry names this package's directory.
            adapter_entry = adapter_allowlist[distribution]
            expected_dir = package_dir.relative_to(repo_root).as_posix()
            if adapter_entry.get("package_dir") != expected_dir:
                raise CatalogError(
                    f"{distribution}: adapter package_dir disagrees with {expected_dir}"
                )
            if classification != "stateless-protocol-adapter":
                raise CatalogError(
                    f"{distribution}: listed in the adapter allowlist but "
                    f"classified {classification!r} — a stateful module "
                    "published through that lane skips every namespace check"
                )
            release_policy = "adapter allowlist"
            release_path = repo_root / ".github" / "release-adapters.json"
        elif distribution in connector_allowlist:
            connector_entry = connector_allowlist[distribution]
            expected_dir = package_dir.relative_to(repo_root).as_posix()
            if connector_entry.get("package_dir") != expected_dir:
                raise CatalogError(
                    f"{distribution}: connector package_dir disagrees with "
                    f"{expected_dir}"
                )
            if classification not in {
                "stateless-protocol-adapter",
                "stateless-sql-adapter",
            }:
                raise CatalogError(
                    f"{distribution}: listed in the connector allowlist but "
                    f"classified {classification!r}"
                )
            release_policy = "connector allowlist"
            release_path = repo_root / ".github" / "release-connectors.json"
        elif distribution in contract_allowlist:
            contract_entry = contract_allowlist[distribution]
            expected_dir = package_dir.relative_to(repo_root).as_posix()
            if contract_entry.get("package_dir") != expected_dir:
                raise CatalogError(
                    f"{distribution}: contract package_dir disagrees with "
                    f"{expected_dir}"
                )
            if classification != "stateless-contract-catalogue":
                raise CatalogError(
                    f"{distribution}: listed in the contract allowlist but "
                    f"classified {classification!r} — the contract lane refuses "
                    "provider I/O, so a package published through it must be "
                    "classified as the thing that has none"
                )
            release_policy = "contract allowlist"
            release_path = repo_root / ".github" / "release-contracts.json"
        elif distribution in DEDICATED_RELEASE_WORKFLOWS:
            release_policy = "dedicated workflow"
            release_path = repo_root / DEDICATED_RELEASE_WORKFLOWS[distribution]
        else:
            release_policy = "not allowlisted"
            release_path = None

        records.append(
            ModuleRecord(
                distribution=distribution,
                version=str(poetry["version"]),
                classification=classification,
                evidence_status=str(dossier["status"]),
                source_mode=str(dossier["source_mode"]),
                owner=str(dossier["owner"]),
                contract=str(dossier["contract"]),
                contract_consumers=_string_tuple(
                    dossier.get("contract_consumers"),
                    field="contract_consumers",
                    package=distribution,
                ),
                candidate_consumers=_string_tuple(
                    dossier.get("candidate_consumers"),
                    field="candidate_consumers",
                    package=distribution,
                ),
                package_dir=package_dir,
                dossier_path=dossier_path,
                manifest_path=manifest_path,
                persistence_plane=persistence_plane,
                installation_sets=installation_sets,
                db_schema=db_schema,
                kernel_requirement=_kernel_requirement(poetry.get("dependencies", {})),
                release_policy=release_policy,
                release_path=release_path,
            )
        )

    discovered = {record.distribution for record in records}
    lanes = (allowlist, adapter_allowlist, connector_allowlist, contract_allowlist)
    # Four lanes make double-listing reachable in a way three did not: the
    # branch chain above resolves to the FIRST match, so a package in two
    # allowlists would be published by one lane while silently claiming the
    # other's guarantees. Refuse the overlap rather than pick a winner.
    overlapping = sorted(
        distribution
        for distribution in set().union(*lanes)
        if sum(distribution in lane for lane in lanes) > 1
    )
    if overlapping:
        raise CatalogError(
            "packages listed in more than one release lane: " + ", ".join(overlapping)
        )
    orphaned = sorted(set().union(*lanes) - discovered)
    if orphaned:
        raise CatalogError(
            "release allowlist names packages absent from the catalogue inputs: "
            + ", ".join(orphaned)
        )
    return tuple(sorted(records, key=lambda record: record.distribution))


def _relative_link(repo_root: Path, path: Path) -> str:
    return "../" + path.relative_to(repo_root).as_posix()


def _cell(value: str) -> str:
    return " ".join(value.split()).replace("|", r"\|")


def _codes(values: tuple[str, ...]) -> str:
    return ", ".join(f"`{value}`" for value in values) if values else "—"


def _persistence_cell(record: ModuleRecord, repo_root: Path) -> str:
    label = record.persistence_plane
    if record.db_schema:
        label += f" · `{record.db_schema}`"
    if record.manifest_path is None:
        return label
    return f"[{label}]({_relative_link(repo_root, record.manifest_path)})"


def _installation_cell(record: ModuleRecord) -> str:
    """What the lineage can BUILD — never what this assembly installs."""
    if not record.installation_sets:
        return "—"
    if record.installation_sets == ("atomic",):
        return "atomic (all declared planes)"
    return ", ".join(f"`{entry}`" for entry in record.installation_sets)


def _selection_cell(
    record: ModuleRecord, selections: dict[str, str], installed: frozenset[str]
) -> str:
    """What THIS assembly installs — distinct from what the module can build.

    Three outcomes, and keeping them apart is the point. A module the assembly
    does not compose is simply not installed here. A composed selectable module
    with no selection is an INVALID assembly under ADR-0028 § 2, which is a
    finding. A composed atomic module has nothing to choose.
    """
    if record.persistence_plane in {"stateless", "n/a"}:
        return "—"
    module_key = record.distribution.removeprefix("dotmac-").replace("-", "_")
    if module_key not in installed:
        return "not installed here"
    chosen = selections.get(module_key)
    if chosen is not None:
        return f"`{chosen}`"
    if record.installation_sets == ("atomic",):
        return "atomic — no selection required"
    return "**not selected — invalid assembly**"


def _release_cell(record: ModuleRecord, repo_root: Path) -> str:
    if record.release_path is None:
        return record.release_policy
    target = _relative_link(repo_root, record.release_path)
    return f"[{record.release_policy}]({target})"


def render_catalog(repo_root: Path = REPO_ROOT) -> str:
    records = discover_modules(repo_root)
    selections = assembly_selections(repo_root)
    installed = assembly_installed(repo_root)
    lines = [
        "# Composable module catalogue",
        "",
        "<!-- Generated by scripts/module_catalog.py. Do not edit by hand. -->",
        "",
        "This is the discovery view for reusable Starter distributions. It joins",
        "facts from the files that already own them; it is not another module",
        "registry. Regenerate it with `make module-catalog` and verify it with",
        "`make module-catalog-check`.",
        "",
        "A **module** is a reusable distribution. An **assembly** selects and pins",
        "modules for one application. A **profile/stack** is a named assembly",
        "selection. Each application remains authoritative for its installed pins;",
        "`ModuleRegistry.inventory_payload()` reports that deployment-local state.",
        "",
        "## Reading the evidence",
        "",
        "- `audit-complete` means the boundary and source inventory are complete; it",
        "  does **not** mean a product has adopted the contract.",
        "- `adopted` means exactly one real contract consumer has cut over.",
        "- `reuse-proven` means at least two independent consumers exercise the same",
        "  contract.",
        "- `historical-pre-rule` and `audit-required` are exact grandfathered debt,",
        "  not entry states for a new package.",
        "- A release allowlist row means the workflow may publish the package. It is",
        "  neither proof that a version was published nor proof of adoption.",
        "",
        "### Planes: three different questions (ADR-0028)",
        "",
        "- **Module capability** — which planes the module owns tables for.",
        "  Read from the text of the manifest: records handed to it without a",
        "  written `tables=` count as tenant tables.",
        "- **Supported installation sets** — what its one lineage can be asked to",
        "  build. `atomic` is the historical contract: every declared plane installs",
        "  together, and there is nothing for an assembly to choose.",
        "- **This assembly installs** — what `app/assembly.py` actually selects.",
        "  `not installed here` means this assembly does not compose the module at",
        "  all. A composed selectable module showing **not selected** is an invalid",
        "  assembly, not a default; ADR-0028 § 2 makes omission fail rather than",
        "  infer.",
        "",
        "Capability is not intent. A module that *can* build a platform plane has",
        "not thereby installed one, and reading the first as the second is the",
        "confusion ADR-0028 supersedes ADR-0027 to remove.",
        "",
        "## Catalogue",
        "",
        "| Distribution | Classification | Evidence | Module capability "
        "| Supported installation sets | This assembly installs | Release policy "
        "| Declared version | Kernel requirement | Proven consumers | "
        "Candidate consumers |",
        "|---|---|---|---|---|---|---|---:|---|---|---|",
    ]

    for record in records:
        readme = record.package_dir / "README.md"
        package_target = readme if readme.is_file() else record.dossier_path
        distribution = (
            f"[`{record.distribution}`]({_relative_link(repo_root, package_target)})"
        )
        evidence = (
            f"[`{record.evidence_status}`]"
            f"({_relative_link(repo_root, record.dossier_path)})"
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    distribution,
                    CLASSIFICATION_LABELS[record.classification],
                    evidence,
                    _persistence_cell(record, repo_root),
                    _installation_cell(record),
                    _selection_cell(record, selections, installed),
                    _release_cell(record, repo_root),
                    f"`{record.version}`",
                    f"`{record.kernel_requirement}`"
                    if record.kernel_requirement
                    else "—",
                    _codes(record.contract_consumers),
                    _codes(record.candidate_consumers),
                )
            )
            + " |"
        )

    lines.extend(
        [
            "",
            "## Contracts and ownership",
            "",
            "The dossier linked from each entry remains authoritative for source",
            "paths, parity tests, first cutover, drift proof, local-copy retirement",
            "and the next gate.",
            "",
        ]
    )

    for record in records:
        readme = record.package_dir / "README.md"
        package_target = readme if readme.is_file() else record.dossier_path
        package_link = _relative_link(repo_root, package_target)
        dossier_link = _relative_link(repo_root, record.dossier_path)
        lines.extend(
            [
                f"### [`{record.distribution}`]({package_link})",
                "",
                f"- **Owner:** {_cell(record.owner)}",
                f"- **Contract:** {_cell(record.contract)}",
                f"- **Evidence:** `{record.evidence_status}` from "
                f"[`EXTRACTION.toml`]({dossier_link}); "
                f"source mode `{record.source_mode}`.",
                f"- **Proven consumers:** {_codes(record.contract_consumers)}.",
                f"- **Candidate consumers:** {_codes(record.candidate_consumers)}.",
                "",
            ]
        )

    return "\n".join(lines)


def _check(output: Path, expected: str) -> int:
    if not output.is_file():
        print(f"{output} is missing; run make module-catalog", file=sys.stderr)
        return 1
    actual = output.read_text(encoding="utf-8")
    if actual == expected:
        return 0
    print(f"{output} is stale; run make module-catalog", file=sys.stderr)
    diff = difflib.unified_diff(
        actual.splitlines(),
        expected.splitlines(),
        fromfile=str(output),
        tofile="generated module catalogue",
        lineterm="",
    )
    for line in list(diff)[:80]:
        print(line, file=sys.stderr)
    return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if the committed catalogue differs from its machine sources",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="catalogue path (defaults to docs/MODULE_CATALOG.md)",
    )
    parser.add_argument(
        "--relationships",
        action="store_true",
        help="write (or --check) docs/RELATIONSHIPS.md; imports the app",
    )
    parser.add_argument(
        "--journeys",
        action="store_true",
        help="write (or --check) docs/JOURNEYS.md; composes the app aside",
    )
    parser.add_argument(
        "--components",
        action="store_true",
        help="write (or --check) docs/COMPONENTS.md; reads files and git only",
    )
    parser.add_argument(
        "--figures", action="store_true", help="print the twelve figures"
    )
    parser.add_argument(
        "--completeness-check",
        metavar="BASE",
        help="refuse a new definition that isn't complete, against that commit",
    )
    parser.add_argument(
        "--results",
        type=Path,
        help="a test result file of this commit, for the passed column",
    )
    parser.add_argument(
        "--together",
        type=Path,
        help="what `tests/composition_case.py together` wrote at this commit",
    )
    parser.add_argument(
        "--pages-to",
        type=Path,
        help="with --relationships and --results: write the two pages of a run "
        "into this folder, never over the committed ones",
    )
    parser.add_argument(
        "--scenarios-required",
        action="store_true",
        help="with --pages-to, for a whole run: fail on a journey scenario that "
        "was skipped or is in no result",
    )
    return parser


def _journeys(args: argparse.Namespace, run: dict[str, object] | None) -> int:
    from scripts import journey_register

    data = journey_register.gather(journey_register.ROOT, run)
    page = journey_register.render_page(data)
    path = journey_register.ROOT / journey_register.PAGE
    if args.check:
        return _check(path, page)
    path.write_text(page, encoding="utf-8")
    print(f"wrote {path}")
    return 0


def _components(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import component_register as register

    try:
        page = register.render_page(register.gather(register.REPO))
    except (register.Refused, OSError, ValueError) as exc:
        print(f"component register refused: {exc}", file=sys.stderr)
        return 2
    path = register.REPO / register.PAGE
    if args.check:
        return _check(path, page)
    path.write_text(page, encoding="utf-8")
    print(f"wrote {path}")
    return 0


def _register(args: argparse.Namespace) -> int:
    """The relationship page or the figures; these two import the application."""
    sys.path.insert(0, str(REPO_ROOT))
    from scripts import relationship_register as register

    if args.journeys and not (args.relationships or args.figures):
        if not args.completeness_check:
            return _journeys(args, register._run(args.results))
    if args.pages_to:
        # a run's pages: a file the register would not take is an error here
        for held_file in (args.results, args.together):
            if held_file is not None and register._run(held_file) is None:
                print(
                    f"not registered: {held_file.name} is missing, of another "
                    "commit, or the tree has changes",
                    file=sys.stderr,
                )
                return 2
    data = register.gather(args.results, args.together)
    if args.completeness_check:
        from scripts import completeness_check

        return completeness_check.check(data, args.completeness_check)
    if args.figures:
        print(register.render_figures(data), end="")
        return 0
    from scripts import completeness_check

    page = register.render_page(data)
    held = completeness_check.render_state(data)
    from scripts import journey_register

    journeys = journey_register.render_page(data["journeys"])
    journey_page = register.ROOT / journey_register.PAGE
    if args.pages_to:
        args.pages_to.mkdir(parents=True, exist_ok=True)
        for source, text in ((register.PAGE, page), (journey_page, journeys)):
            (args.pages_to / source.name).write_text(text, encoding="utf-8")
        print(f"wrote {register.PAGE.name} and {journey_page.name} to the folder")
        # a file that exists proves nothing: what it leaves out is named
        relationships, scenarios = register.unrecorded(
            data, register._run(args.results)
        )
        for name in scenarios:
            print(f"NOT RUN scenario {name}")
        for name in relationships:
            print(f"NO RESULT relationship {name}")
        return register.pages_exit(
            relationships, scenarios, scenarios_required=args.scenarios_required
        )
    if args.check:
        return (
            _check(register.PAGE, page)
            or _check(completeness_check.FILE, held)
            or _check(journey_page, journeys)
        )
    journey_page.write_text(journeys, encoding="utf-8")
    register.PAGE.write_text(page, encoding="utf-8")
    completeness_check.FILE.write_text(held, encoding="utf-8")
    print(f"wrote {register.PAGE}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.scenarios_required and not args.pages_to:
        print("--scenarios-required goes with --pages-to only")
        return 2
    if args.pages_to and (args.check or not args.relationships or not args.results):
        print("--pages-to goes with --relationships and --results only")
        return 2
    if args.components:
        return _components(args)
    if args.relationships or args.figures or args.journeys or args.completeness_check:
        return _register(args)
    try:
        rendered = render_catalog()
    except (CatalogError, KeyError, OSError, tomllib.TOMLDecodeError) as exc:
        print(f"module catalogue refused: {exc}", file=sys.stderr)
        return 2

    if args.check:
        return _check(args.output, rendered)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
