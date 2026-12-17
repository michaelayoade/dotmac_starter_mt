"""The module release path is gated by a closed, checked-in allowlist.

What this protects: **a release run cannot build or publish a package nobody
reviewed.** The dispatch input is a string; the allowlist is a diff. Everything
downstream — what gets built, what the wheel must contain, which kernel it may
claim, what tag is written — comes from the allowlist entry, so the gate is also
the source of every fact the release asserts.

Three layers, and all three are tested here because each fails differently:

1. `scripts/release_module.py resolve` refuses an unlisted distribution. This is
   the enforced layer, and the sensitivity proof below is what makes the claim
   more than a comment.
2. The workflow's `choice` input constrains the same names at the UI layer.
   Convenience only — a `workflow_dispatch` API call is not bound by it.
3. This file asserts (1) and (2) agree, so the convenience list cannot drift
   away from the enforced one and quietly offer something the gate refuses.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import site
import subprocess
import sys
import tomllib
import zipfile
from importlib import metadata
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = PROJECT_ROOT / ".github" / "release-modules.json"
WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "release-module.yml"
RECOVERY_WORKFLOW = (
    PROJECT_ROOT / ".github" / "workflows" / "recover-module-release.yml"
)
KERNEL_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "release-kernel.yml"
SCRIPT = PROJECT_ROOT / "scripts" / "release_module.py"


def _source_kernel_version() -> str:
    return tomllib.loads(
        (PROJECT_ROOT / "packages/dotmac-kernel/pyproject.toml").read_text(
            encoding="utf-8"
        )
    )["tool"]["poetry"]["version"]


def _source_ui_version() -> str:
    return tomllib.loads(
        (PROJECT_ROOT / "packages/dotmac-ui/pyproject.toml").read_text(encoding="utf-8")
    )["tool"]["poetry"]["version"]


def _release_module_script():
    spec = importlib.util.spec_from_file_location("release_module", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _executable(path: Path) -> str:
    """Workflow YAML with comment lines removed.

    A substring scan over the raw file matches the workflow's own prose — the
    composition workflow's header says "no `contents: write`", which is exactly
    the string a naive check looks for. Strip comments and the assertion is
    about what the workflow DOES, not what it says about itself.
    """
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _allowlist() -> dict[str, dict]:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))["modules"]


def _resolve(distribution: str, version: str = "") -> subprocess.CompletedProcess:
    argv = [sys.executable, str(SCRIPT), "resolve", distribution]
    if version:
        argv += ["--version", version]
    # The "untrusted input" S603 warns about is this file's own literals — the
    # impostor names below, which exist precisely to prove the gate refuses
    # them. The interpreter and script path are both resolved constants.
    return subprocess.run(argv, capture_output=True, text=True)  # noqa: S603


# ── The gate ─────────────────────────────────────────────────────────────────


def test_an_unallowlisted_package_cannot_be_resolved() -> None:
    """SENSITIVITY PROOF. Without this, "the allowlist gates the release" is an
    assertion about a file nobody proved is consulted.

    Every downstream step — build, inspect, smoke, publish — takes its target
    from `resolve`. A non-zero exit here is what stops the workflow before
    `poetry build` ever runs.
    """
    for impostor in (
        "dotmac-kernel",  # real, but released by its OWN workflow
        "dotmac-ui",  # same
        # A real package in `packages/`, deliberately not listed in the MODULE
        # lane because it is a stateless protocol adapter. This keeps the proof
        # grounded in an existing distribution after Template Studio's
        # supply-only module release was authorized, and proves lane identity
        # rather than merely proving that invented names fail.
        "dotmac-app-sync",
        "packages/dotmac-release-catalog",  # a path, not a distribution
        "../../etc/passwd",  # a traversal attempt
        "",  # empty
    ):
        result = _resolve(impostor)
        assert result.returncode != 0, f"{impostor!r} was resolved"
        assert "not an allowlisted module" in result.stderr, impostor


def test_an_allowlisted_module_resolves_and_emits_its_facts() -> None:
    """Specificity for the impostor test above: it must refuse because the
    name is not listed, not because `resolve` refuses everything.

    The allowlist is not uniform: some entries declare a PEP 440 local
    version segment (`+dev` today) and must be refused for THAT reason, never
    for their name being unlisted -- that distinction is what keeps this test
    a non-vacuity control for the impostor test above rather than something a
    resolver that refuses every input could pass. So the allowlist is
    partitioned by a DERIVED predicate (each distribution's own declared
    version, read from its own pyproject.toml) rather than asserted to behave
    one way for all of it:

    - No local segment: `resolve` must succeed and emit well-formed facts,
      including a tag containing no `+` -- a real release coordinate never
      carries one.
    - Local segment: `resolve` must refuse, the refusal must name the
      local-segment reason, and it must NOT contain "not an allowlisted
      module" -- that phrase is the impostor test's signature, and seeing it
      here would mean this partition is failing for the wrong reason.

    The clean partition must be non-empty. The local-segment partition may be
    empty when every development marker has been allocated; the planted
    control below keeps that refusal reachable without requiring real
    repository debt solely to exercise a guard.
    """
    clean: list[str] = []
    local_segment: list[str] = []
    for distribution, entry in _allowlist().items():
        declared = tomllib.loads(
            (PROJECT_ROOT / entry["package_dir"] / "pyproject.toml").read_text(
                encoding="utf-8"
            )
        )["tool"]["poetry"]["version"]
        (local_segment if "+" in declared else clean).append(distribution)

    assert clean, (
        "no allowlisted distribution declares a version without a local "
        "segment -- this sweep can no longer prove that `resolve` succeeds "
        "on anything, so the impostor test above has lost its non-vacuity "
        "control"
    )
    for distribution in clean:
        result = _resolve(distribution)
        assert result.returncode == 0, result.stderr
        emitted = dict(
            line.split("=", 1) for line in result.stdout.strip().splitlines()
        )
        assert emitted["package_dir"].startswith("packages/")
        assert emitted["tag"].startswith(emitted["tag_prefix"])
        assert "+" not in emitted["tag"], emitted["tag"]

    for distribution in local_segment:
        result = _resolve(distribution)
        assert result.returncode != 0, (
            f"{distribution} declares a local version segment but resolved "
            f"successfully: {result.stdout}"
        )
        assert "local version segment" in result.stderr, result.stderr
        assert "not an allowlisted module" not in result.stderr, result.stderr


def test_a_planted_local_version_segment_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the local-version refusal live when the repository has no real
    ``+dev`` candidate. A release gate must not depend on accepted source debt
    continuing to exist merely to retain its negative control.
    """
    module = _release_module_script()
    entry = {"distribution": "dotmac-planted"}
    monkeypatch.setattr(module, "resolve", lambda _distribution: entry)
    monkeypatch.setattr(
        module,
        "_declared",
        lambda _entry: {
            "name": "dotmac-planted",
            "version": "0.1.0a1+dev",
            "dependencies": {},
        },
    )

    with pytest.raises(SystemExit) as refused:
        module.cmd_resolve(
            argparse.Namespace(distribution="dotmac-planted", version="")
        )

    assert "local version segment" in str(refused.value)
    assert "0.1.0a1+dev" in str(refused.value)


def _files_declared_version() -> str:
    return tomllib.loads(
        (PROJECT_ROOT / "packages/dotmac-files/pyproject.toml").read_text(
            encoding="utf-8"
        )
    )["tool"]["poetry"]["version"]


def test_files_resolves_cleanly_now_that_a_successor_is_allocated() -> None:
    """`0.1.0a3+dev` deliberately allocated nothing while the recorded
    `conflict_savepoint` repair changed this package's importable source. A
    successor (`0.1.0a4`) has now been allocated, so `dotmac-files` must
    resolve exactly like any other allowlisted module with no local segment:
    both with no `--version` dispatched (the allowlist sweep's own path into
    `resolve`) and with the exact declared value dispatched (the equality
    check `cmd_resolve` runs before the local-segment check ever fires).

    The version is never hardcoded here -- it is read from the package's own
    `pyproject.toml` -- so this test tracks whatever is currently allocated
    rather than pinning `0.1.0a4` as a literal.
    """
    declared = _files_declared_version()
    assert "+" not in declared, (
        f"dotmac-files declares {declared!r}, which still carries a local "
        "version segment -- the allocation this test exercises has not "
        "landed, or was reverted."
    )

    for dispatched_version in (None, declared):
        result = _resolve("dotmac-files", version=dispatched_version or "")
        assert result.returncode == 0, result.stderr
        emitted = dict(
            line.split("=", 1) for line in result.stdout.strip().splitlines()
        )
        assert emitted["version"] == declared
        assert emitted["tag"] == f"{emitted['tag_prefix']}{declared}"
        assert "+" not in emitted["tag"], emitted["tag"]


def test_files_dispatch_mismatch_is_diagnosed_as_a_mismatch_not_a_local_segment() -> (
    None
):
    """Dispatching a version that does not match the declared one must be
    refused with the version-mismatch diagnostic, not confused with the
    (now-resolved) local-segment refusal -- the two refusals must never be
    confused, in either direction. The mismatched value is derived from the
    declared one (never a hardcoded literal) so this test tracks whatever
    version is currently allocated.
    """
    declared = _files_declared_version()
    assert "+" not in declared, (
        f"dotmac-files declares {declared!r}, which still carries a local "
        "version segment -- this test's premise about the mismatch "
        "diagnostic assumes a clean declared version."
    )
    mismatched = f"{declared}.not-the-declared-version"

    result = _resolve("dotmac-files", version=mismatched)

    assert result.returncode != 0, (
        f"resolving --version {mismatched!r} against a tree declaring "
        f"{declared!r} succeeded: {result.stdout}"
    )
    assert mismatched in result.stderr, result.stderr
    assert declared in result.stderr, result.stderr
    assert "!= package version" in result.stderr, result.stderr
    assert "local version segment" not in result.stderr, result.stderr


def test_an_allowlisted_module_without_a_local_segment_still_resolves() -> None:
    """POSITIVE CONTROL. Without this, a resolver that refused every
    resolution (not just local-segment ones) would still pass every test
    above -- this is the non-vacuity half.

    The distribution is DERIVED, not hardcoded: the first allowlist entry
    whose declared pyproject version carries no PEP 440 local segment.
    """
    candidate = None
    for distribution, entry in sorted(_allowlist().items()):
        declared = tomllib.loads(
            (PROJECT_ROOT / entry["package_dir"] / "pyproject.toml").read_text(
                encoding="utf-8"
            )
        )["tool"]["poetry"]["version"]
        if "+" not in declared:
            candidate = (distribution, declared)
            break
    assert candidate is not None, (
        "every allowlisted distribution declares a local version segment -- "
        "there is no distribution left to prove the resolver still resolves "
        "a normal version"
    )
    distribution, declared = candidate

    result = _resolve(distribution)

    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
    assert emitted["version"] == declared
    assert emitted["tag"] == f"{emitted['tag_prefix']}{declared}"


def test_imports_is_release_allowlisted_for_the_erp_first_adopter() -> None:
    declared = tomllib.loads(
        (PROJECT_ROOT / "packages/dotmac-imports/pyproject.toml").read_text()
    )["tool"]["poetry"]["version"]
    result = _resolve("dotmac-imports", version=declared)
    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
    assert emitted["kernel_floor"] == "0.1.0a56"
    assert emitted["db_schema"] == "mod_imports"
    assert emitted["version"] == declared
    assert emitted["tag"] == f"dotmac-imports-v{declared}"


def test_inbox_operations_is_release_allowlisted_for_the_sub_cutover() -> None:
    """Publication is the first executable gate in Sub's named adoption.

    A dossier naming Sub is not enough: without this closed-list row the
    release workflow refuses the distribution and Sub cannot pin immutable
    artifacts for its backfill and shadow phases.
    """
    result = _resolve("dotmac-inbox-operations", version="0.1.0a5")
    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
    assert emitted["kernel_floor"] == "0.1.0a91"
    assert emitted["db_schema"] == "mod_inbox_ops"
    assert emitted["tag"] == "dotmac-inbox-operations-v0.1.0a5"


def test_service_catalog_is_release_allowlisted_for_the_sub_shadow() -> None:
    """Sub needs one immutable package coordinate before it can prove parity.

    Publication opens that adoption lane without moving technical-catalogue
    authority: Sub remains the writer until its backfill, full-cohort shadow
    comparison and local-writer retirement gates pass.
    """
    result = _resolve("dotmac-service-catalog", version="0.1.0a1")
    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
    assert emitted["kernel_floor"] == "0.1.0a91"
    assert emitted["db_schema"] == "mod_svc_cat"
    assert emitted["tag"] == "dotmac-service-catalog-v0.1.0a1"


def test_document_rendering_is_allowlisted_as_an_explicitly_stateless_module() -> None:
    """A stateless module is not a protocol adapter and owns no fake schema.

    The null schema is an asserted shape: the resolver has already compared it
    to the manifest's absent short code and migration prefix.  Omitting the
    output entirely keeps downstream steps from mistaking an empty string for
    an unknown schema.
    """
    result = _resolve("dotmac-document-rendering", version="0.1.0a2")
    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert emitted["kernel_floor"] == "0.1.0a103"
    assert emitted["release_shape"] == "stateless"
    assert "db_schema" not in emitted
    assert emitted["tag"] == "dotmac-document-rendering-v0.1.0a2"


def test_release_smoke_executes_against_a_real_stateless_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR-time canary for the embedded script the release runs in a clean venv.

    The first real Document Rendering dispatch reached this script and failed
    because it read ``manifest.stateful`` while ModuleManifest exposes
    ``is_stateful``. Importing ``release_module.py`` cannot catch an attribute
    lookup inside a string, so execute that exact string against a real kernel
    manifest and a synthetic installed-package path.
    """
    from dotmac_kernel.modules import ModuleManifest

    release = _release_module_script()
    probe = ModuleType("release_smoke_probe")
    probe.__file__ = str(
        PROJECT_ROOT / "site-packages-fixture" / "release_smoke_probe" / "__init__.py"
    )
    probe.module = ModuleManifest(
        code="release_smoke_probe",
        version="1.0.0",
        core=False,
    )
    monkeypatch.setitem(sys.modules, probe.__name__, probe)

    declaration = ModuleType("release_smoke_probe.manifest")
    declaration.__file__ = probe.__file__
    declaration.module = probe.module
    monkeypatch.setitem(sys.modules, declaration.__name__, declaration)
    monkeypatch.setattr(
        site, "getsitepackages", lambda: [str(Path(probe.__file__).parent)]
    )
    monkeypatch.setattr(
        metadata,
        "distribution",
        lambda _: SimpleNamespace(
            version="1.0.0",
            files=[probe.__file__],
            locate_file=lambda path: path,
        ),
    )
    script = release._REGISTER.format(
        names=[
            {
                "distribution": "release-smoke-probe",
                "version": "1.0.0",
                "code": "release_smoke_probe",
                "dependencies": (),
                "import_name": "release_smoke_probe",
                "manifest_attr": "module",
                "db_schema": None,
            }
        ]
    )
    exec(script, {})  # noqa: S102  # nosec B102 - the checked-in release script


def test_ticketing_is_release_allowlisted_with_its_schema_allocation() -> None:
    """The gate the ERP-first ticket adoption programme had to pass first.

    A module absent from the allowlist is not merely unreleased — it is
    unreleasable, so `first_cutover` names a cutover no product can begin. The
    kernel floor is `0.1.0a61`, and deliberately NOT the `0.1.0a39` that added
    `TICKETING_MIGRATION_OWNER` to `MIGRATION_OWNER_LEDGER`. This module's floor
    has been raised by a kernel CAPABILITY rather than by its own namespace row,
    three times now: `platform_tables` (ADR-0023, dual-plane), the logical
    prerequisite contract (ADR-0006 D1 amendment, a56), and explicit plane
    selection (ADR-0028, a61) — its manifest declares `supported_plane_sets` and
    its lineage reads the assembly's selection, neither of which an earlier
    kernel can even import. The floor is always the highest capability the
    module actually consumes.
    """
    result = _resolve("dotmac-ticketing", version="0.1.0a4")
    assert result.returncode == 0, result.stderr
    emitted = dict(line.split("=", 1) for line in result.stdout.strip().splitlines())
    assert emitted["kernel_floor"] == "0.1.0a61"
    assert emitted["db_schema"] == "mod_tkt"
    assert emitted["tag"] == "dotmac-ticketing-v0.1.0a4"


#: The only distributions whose `allowed_requires` may carry `alembic`, each
#: because it ships per-plane link helpers that emit DDL into a CONSUMING
#: product's own migration lineage — which makes `from alembic import op` a real
#: runtime import rather than a build-time one.
#:
#: `dotmac-billing` joined `dotmac-ticketing` on 2026-08-23. It is a second
#: instance of the same mechanism, not the copy-paste spread the original
#: single-module form warned about: `dotmac_billing.linking` says in its own
#: docstring that "the helpers emit a link table into the adopter's own
#: migration lineage", and carries the identical tenant-composite-FK-with-forced
#: RLS versus platform-revoke split.
#:
#: Membership is by MECHANISM, never by convenience. A module that merely wants
#: the dependency does not qualify; one that emits DDL into someone else's
#: lineage does, and must be added here deliberately.
LINK_HELPER_DISTRIBUTIONS: frozenset[str] = frozenset(
    {"dotmac-ticketing", "dotmac-billing"}
)


def test_only_link_helper_modules_may_require_alembic_at_runtime() -> None:
    """Specificity for the allowlist entries' widened `allowed_requires`."""
    for distribution, entry in _allowlist().items():
        permits_alembic = "alembic" in entry["wheel_contents"]["allowed_requires"]
        expected = distribution in LINK_HELPER_DISTRIBUTIONS
        assert permits_alembic == expected, distribution


def test_every_alembic_exception_actually_imports_alembic() -> None:
    """The exemption states an ENFORCEABLE premise (ADR-0018).

    Listing a distribution above claims it imports Alembic at runtime. If that
    stopped being true the entry would silently become a permission nobody
    needs, so the claim is checked against the source rather than trusted — the
    same reason the allowlist verifies a schema against the manifest instead of
    believing the JSON.
    """
    for distribution in sorted(LINK_HELPER_DISTRIBUTIONS):
        package = distribution.replace("-", "_")
        linking = (
            PROJECT_ROOT / "packages" / distribution / "src" / package / "linking.py"
        )
        assert linking.is_file(), f"{distribution} has no linking module"
        assert "from alembic import op" in linking.read_text(encoding="utf-8"), (
            f"{distribution} is exempted to require alembic but its linking "
            "module does not import it — remove the exemption or the dependency"
        )


def test_a_mismatched_version_is_refused_rather_than_inferred() -> None:
    """The dispatched version must equal the package's. Inferring it would let a
    typo publish a version whose number nobody chose."""
    distribution = next(iter(_allowlist()))
    result = _resolve(distribution, version="9.9.9")
    assert result.returncode != 0
    assert "!= package version" in result.stderr


# ── The allowlist tells the truth about the repository ───────────────────────


@pytest.mark.parametrize("distribution", sorted(_allowlist()))
def test_each_entry_matches_the_package_it_names(distribution: str) -> None:
    entry = _allowlist()[distribution]
    package = PROJECT_ROOT / entry["package_dir"]
    manifest = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"
    ]["poetry"]

    assert manifest["name"] == distribution
    assert manifest["dependencies"]["dotmac-kernel"] == f">={entry['kernel_floor']}"
    # The import name and manifest attribute must actually exist, or every
    # verification step would fail only after a wheel had been built.
    assert (package / "src" / entry["import_name"] / "manifest.py").is_file()
    assert entry["tag_prefix"] == f"{distribution}-v"


@pytest.mark.parametrize("distribution", sorted(_allowlist()))
def test_runtime_dependency_policy_matches_each_package_before_release(
    distribution: str,
) -> None:
    """PR-time twin of the wheel metadata check.

    The release workflow reads dependencies from built METADATA. Waiting until
    then to discover that a reviewed runtime dependency is absent from the
    allowlist turns publication into the first integration test. Both surfaces
    come from checked-in files, so drift is a pull-request failure instead.
    """
    entry = _allowlist()[distribution]
    package = PROJECT_ROOT / entry["package_dir"]
    manifest = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"
    ]["poetry"]

    declared = set(manifest["dependencies"])
    permitted = set(entry["wheel_contents"]["allowed_requires"])
    assert declared == permitted, (
        f"{distribution} declares {sorted(declared)}, but its release policy "
        f"permits {sorted(permitted)}"
    )


def test_brand_profiles_local_smoke_dependency_is_derived_from_policy() -> None:
    """The release that exposed the gap, plus its sensitivity proof.

    ``dotmac-brand-profiles`` is the first module with a permitted first-party
    dependency beyond the separately handled kernel. The pre-publish smoke must
    therefore build ``dotmac-ui`` from this exact checkout. Removing that name
    from the reviewed wheel policy must also remove the local artifact; otherwise
    discovery has become an unreviewed repository-wide dependency collector.
    """
    module = _release_module_script()
    entry = module.resolve("dotmac-brand-profiles")

    dependencies = module.local_first_party_dependencies(entry)
    assert [path.relative_to(PROJECT_ROOT).as_posix() for path in dependencies] == [
        "packages/dotmac-ui"
    ]

    planted = {
        **entry,
        "wheel_contents": {
            **entry["wheel_contents"],
            "allowed_requires": [
                name
                for name in entry["wheel_contents"]["allowed_requires"]
                if name != "dotmac-ui"
            ],
        },
    }
    assert module.local_first_party_dependencies(planted) == []


def test_verify_wheel_installs_every_first_party_wheel_by_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target, kernel and first-party dependency wheels reach pip as exact
    paths — never as names an index could satisfy — their provenance is proven
    in an isolated interpreter, and the kernel/dependency wheels are recorded
    by filename and SHA-256."""
    module = _release_module_script()
    commands: list[list[str]] = []
    module_version = tomllib.loads(
        (PROJECT_ROOT / "packages/dotmac-brand-profiles/pyproject.toml").read_text(
            encoding="utf-8"
        )
    )["tool"]["poetry"]["version"]
    module_wheel = f"dotmac_brand_profiles-{module_version}-py3-none-any.whl"
    kernel_version = _source_kernel_version()
    kernel_wheel = f"dotmac_kernel-{kernel_version}-py3-none-any.whl"
    ui_wheel = f"dotmac_ui-{_source_ui_version()}-py3-none-any.whl"

    dirs = {}
    for name, wheel in (
        ("module-dist", module_wheel),
        ("kernel-dist", kernel_wheel),
        ("first-party-dist", ui_wheel),
    ):
        directory = tmp_path / name
        directory.mkdir()
        distribution, version = wheel.split("-")[:2]
        with zipfile.ZipFile(directory / wheel, "w") as archive:
            archive.writestr(
                f"{distribution}-{version}.dist-info/METADATA",
                f"Name: {distribution.replace('_', '-')}\nVersion: {version}\n",
            )
        (directory / "ignored.tar.gz").write_bytes(b"sdist")
        dirs[name] = directory

    monkeypatch.setattr(
        module,
        "_venv",
        lambda _path: (tmp_path / "python", tmp_path / "pip"),
    )
    monkeypatch.setattr(module, "_verify_installed", lambda *_args: None)

    def fake_run(command: list[str], *, check: bool, **_kwargs: object):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    manifest = tmp_path / "out" / "smoke-dependencies.json"
    module.cmd_verify_wheel(
        argparse.Namespace(
            distribution="dotmac-brand-profiles",
            dist=str(dirs["module-dist"]),
            kernel_dist=str(dirs["kernel-dist"]),
            dependency_dist=[str(dirs["first-party-dist"])],
            emit_dependency_manifest=str(manifest),
        )
    )

    install, provenance = commands
    assert "--find-links" not in install
    wheels = [arg for arg in install if arg.endswith(".whl")]
    assert sorted(Path(arg).name for arg in wheels) == [
        module_wheel,
        kernel_wheel,
        ui_wheel,
    ]
    assert provenance[1] == "-I"
    assert "direct_url.json" in provenance[3]

    recorded = json.loads(manifest.read_text())
    assert recorded["schema"] == "SmokeDependencyWheels.v1"
    assert [w["filename"] for w in recorded["wheels"]] == [
        kernel_wheel,
        ui_wheel,
    ]
    assert all(len(w["sha256"]) == 64 for w in recorded["wheels"])


def test_local_dependency_builder_builds_the_discovered_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery must drive a real Poetry build into the shared link directory."""
    module = _release_module_script()
    commands: list[tuple[list[str], Path]] = []

    def fake_run(command: list[str], *, cwd: Path, check: bool) -> None:
        assert check is True
        commands.append((command, cwd))

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    output = tmp_path / "dependency-dist"
    module.cmd_build_local_dependencies(
        argparse.Namespace(
            distribution="dotmac-brand-profiles",
            output=str(output),
        )
    )

    assert output.is_dir()
    assert commands == [
        (
            ["poetry", "build", "--output", str(output.resolve())],
            PROJECT_ROOT / "packages" / "dotmac-ui",
        )
    ]


def test_workflow_builds_first_party_artifacts_before_the_wheel_smoke() -> None:
    """Static wiring proof for the protected release path."""
    build = _executable(WORKFLOW).split("build:", 1)[1].split("publish:", 1)[0]
    assert "build-local-dependencies" in build
    assert "--dependency-dist" in build
    assert build.index("build-local-dependencies") < build.index("Release wheel smoke")


@pytest.mark.parametrize("distribution", sorted(_allowlist()))
def test_required_wheel_contents_exist_in_the_source_tree(
    distribution: str,
) -> None:
    """A required path that does not exist in source can never appear in a
    wheel, so the policy would fail every release rather than catch anything."""
    entry = _allowlist()[distribution]
    src = PROJECT_ROOT / entry["package_dir"] / "src"
    for required in entry["wheel_contents"]["required"]:
        assert (src / required).is_file(), required


@pytest.mark.parametrize(
    "distribution",
    sorted(d for d, e in _allowlist().items() if e["db_schema"] is not None),
)
def test_every_migration_on_disk_is_enumerated_in_wheel_contents_required(
    distribution: str,
) -> None:
    """Runs the REAL repository at PR time, before a release is ever
    dispatched, calling the SAME `release_module.migration_extent_
    problems` that `cmd_inspect` calls at release-inspect time — one
    calculation, not two duplicated ones (a prior version of this test
    reimplemented the derivation inline, which is exactly the
    two-copies-can-drift shape `migration_extent_problems` exists to
    close). See `test_migration_extent_problems_*` below for the
    plant/near-miss sensitivity proof that this shared function actually
    fires on an unlisted migration and stays silent on a conforming one —
    this test only proves the CURRENT repository conforms, which is a
    necessary but not sufficient check on its own.
    """
    allow_entry = _allowlist()[distribution]
    entry = {**allow_entry, "package_path": PROJECT_ROOT / allow_entry["package_dir"]}
    problems = _release_module_script().migration_extent_problems(entry)
    assert not problems, f"{distribution}: {problems}"


def test_migration_extent_problems_names_a_planted_unlisted_migration(
    tmp_path: Path,
) -> None:
    """PLANT: an unlisted migration file exists on disk. Sensitivity proof
    for `migration_extent_problems` (AGENTS.md's guard-sensitivity rule)
    — the guard must NAME the planted defect, not merely fail to error.
    """
    package_path = tmp_path / "dotmac-planted"
    versions_dir = package_path / "src" / "dotmac_planted" / "migrations" / "versions"
    versions_dir.mkdir(parents=True)
    (versions_dir / "__init__.py").write_text("")
    (versions_dir / "pl_0001_first.py").write_text("")
    (versions_dir / "pl_0002_unlisted.py").write_text("")
    entry = {
        "package_path": package_path,
        "import_name": "dotmac_planted",
        "db_schema": "mod_planted",
        "wheel_contents": {
            "required": ["dotmac_planted/migrations/versions/pl_0001_first.py"],
        },
    }
    problems = _release_module_script().migration_extent_problems(entry)
    assert len(problems) == 1
    assert "pl_0002_unlisted.py" in problems[0]
    assert "pl_0001_first.py" not in problems[0]


def test_migration_extent_problems_is_silent_on_the_conforming_near_miss(
    tmp_path: Path,
) -> None:
    """NEAR MISS: the identical fixture as the planted-defect test above,
    except `pl_0002_unlisted.py` is ALSO listed in `required` — proving
    the guard does not fire on a conforming tree merely because it
    resembles the planted one (a guard that always fires would pass the
    defect-detection half of the sensitivity proof for the wrong reason).
    """
    package_path = tmp_path / "dotmac-planted"
    versions_dir = package_path / "src" / "dotmac_planted" / "migrations" / "versions"
    versions_dir.mkdir(parents=True)
    (versions_dir / "__init__.py").write_text("")
    (versions_dir / "pl_0001_first.py").write_text("")
    (versions_dir / "pl_0002_unlisted.py").write_text("")
    entry = {
        "package_path": package_path,
        "import_name": "dotmac_planted",
        "db_schema": "mod_planted",
        "wheel_contents": {
            "required": [
                "dotmac_planted/migrations/versions/pl_0001_first.py",
                "dotmac_planted/migrations/versions/pl_0002_unlisted.py",
            ],
        },
    }
    assert _release_module_script().migration_extent_problems(entry) == []


def test_migration_extent_problems_is_silent_for_a_stateless_module(
    tmp_path: Path,
) -> None:
    """A stateless module (`db_schema` is `None`) has no migration lineage
    at all — the guard must not walk a `migrations/versions` directory
    that a stateless module has no reason to have, and must not raise
    (e.g. `FileNotFoundError`) merely because it does not exist."""
    entry = {
        "package_path": tmp_path / "dotmac-stateless-planted",
        "import_name": "dotmac_stateless_planted",
        "db_schema": None,
        "wheel_contents": {"required": []},
    }
    assert _release_module_script().migration_extent_problems(entry) == []


@pytest.mark.parametrize("distribution", sorted(_allowlist()))
def test_the_declared_schema_matches_the_module_manifest(distribution: str) -> None:
    """`db_schema` is asserted at registry-verification time. If the allowlist
    and the manifest disagree, that assertion fails AFTER publication — too
    late to matter."""
    entry = _allowlist()[distribution]
    manifest_path = (
        PROJECT_ROOT
        / entry["package_dir"]
        / "src"
        / entry["import_name"]
        / "manifest.py"
    )
    tree = ast.parse(manifest_path.read_text(encoding="utf-8"))
    declaration = next(
        statement.value
        for statement in tree.body
        if isinstance(statement, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == entry["manifest_attr"]
            for target in statement.targets
        )
        and isinstance(statement.value, ast.Call)
    )
    keywords = {
        keyword.arg: keyword.value
        for keyword in declaration.keywords
        if keyword.arg is not None
    }

    if entry["db_schema"] is None:
        for field in ("short_code", "migration_prefix"):
            value = keywords.get(field)
            assert value is None or (
                isinstance(value, ast.Constant) and value.value is None
            ), f"{distribution}: stateless release declares {field}"
    else:
        short_code = entry["db_schema"].removeprefix("mod_")
        value = keywords["short_code"]
        assert isinstance(value, ast.Constant)
        assert value.value == short_code


def test_a_stateless_manifest_cannot_be_given_a_schema_in_the_allowlist(
    tmp_path: Path,
) -> None:
    """Sensitivity proof for the null half of the release-shape contract."""
    module = _release_module_script()
    entry = {**_allowlist()["dotmac-document-rendering"], "db_schema": "mod_fake"}
    allowlist = tmp_path / "release-modules.json"
    allowlist.write_text(
        json.dumps({"modules": {"dotmac-document-rendering": entry}}),
        encoding="utf-8",
    )
    module.ALLOWLIST = allowlist
    with pytest.raises(SystemExit) as refused:
        module.resolve("dotmac-document-rendering")
    assert "manifest schema None" in str(refused.value)
    assert "mod_fake" in str(refused.value)


def test_the_kernel_is_not_releasable_as_a_module() -> None:
    """It has its own workflow with its own inspection rules — a kernel wheel
    MUST ship compiled CSS and a module wheel must NOT. One workflow covering
    both would weaken whichever check the other cannot satisfy."""
    assert "dotmac-kernel" not in _allowlist()
    assert "dotmac-ui" not in _allowlist()
    assert KERNEL_WORKFLOW.is_file()


# ── The UI layer agrees with the enforced layer ──────────────────────────────


def test_the_workflow_choice_options_match_the_allowlist() -> None:
    """Drift here would offer a maintainer a module the gate then refuses — or,
    worse, quietly stop offering one that is still publishable."""
    source = WORKFLOW.read_text(encoding="utf-8")
    options_block = source.split("options:", 1)[1].split("version:", 1)[0]
    offered = {
        line.strip().removeprefix("- ")
        for line in options_block.splitlines()
        if line.strip().startswith("- ")
    }
    assert offered == set(_allowlist())


def test_the_recovery_workflow_choice_options_match_the_allowlist() -> None:
    source = RECOVERY_WORKFLOW.read_text(encoding="utf-8")
    options_block = source.split("options:", 1)[1].split("version:", 1)[0]
    offered = {
        line.strip().removeprefix("- ")
        for line in options_block.splitlines()
        if line.strip().startswith("- ")
    }
    assert offered == set(_allowlist())


# ── The security sequence is preserved, step for step ────────────────────────


def test_the_release_sequence_matches_the_kernel_workflow() -> None:
    """The module path may not be a weaker version of the kernel path.

    Each of these exists because of a specific failure: publishing from a stale
    branch, publishing bytes other than the ones inspected, publishing after an
    approval whose SHA has since moved, and tagging a release nobody verified
    was installable from the index.
    """
    source = _executable(WORKFLOW)

    assert source.count("assert_current_main.sh") == 3, (
        "main must be asserted before build, before candidate qualification, "
        "and immediately before publication"
    )
    build = source.split("build:", 1)[1].split("publish:", 1)[0]
    publish = source.split("publish:", 1)[1].split("verify:", 1)[0]
    assert build.count("assert_current_main.sh") == 1
    assert build.index("assert_current_main.sh") < build.index("poetry build")
    assert publish.count("assert_current_main.sh") == 2
    assert (
        publish.index("assert_current_main.sh")
        < publish.index("download-artifact")
        < publish.index("release_module.py qualify-candidate")
        < publish.rindex("assert_current_main.sh")
        < publish.index("twine upload")
    ), "fresh-main checks must bracket candidate qualification before upload"
    assert "environment: registry-release" in source
    assert "download-artifact" in source, "publish must use the built bytes"
    assert "poetry build" in source
    assert source.index("poetry build") < source.index("twine upload"), (
        "the build must precede the upload in the same file order"
    )
    # Publication happens once, in the publish job.
    assert source.count("twine upload") == 1
    # The tag is written only in the verify job, after registry verification,
    # via the one fail-closed writer both the release and recovery paths share.
    verify = source.split("verify:", 1)[1]
    assert "tag_module_release.py" in verify
    assert "verify-registry" in verify
    assert verify.index("verify-registry") < verify.index("tag_module_release.py")


def test_publish_re_asserts_the_allowlist_after_approval() -> None:
    """Defence in depth: a tampered `build` output must not smuggle a target
    past the gate while the run sits pending approval."""
    publish = _executable(WORKFLOW).split("publish:", 1)[1].split("verify:", 1)[0]
    assert "release_module.py resolve" in publish


def test_recovery_download_can_resolve_an_sdist_build_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Comparing an sdist still makes pip prepare its build metadata.

    The package itself must come from the private index, but its build backend
    comes from the public dependency index. Omitting the latter made recovery
    fail on ``poetry-core`` before it compared a single byte.
    """
    module = _release_module_script()
    built = tmp_path / "built"
    built.mkdir()
    wheel = built / "dotmac_release_catalog-0.1.0a1-py3-none-any.whl"
    sdist = built / "dotmac_release_catalog-0.1.0a1.tar.gz"
    wheel.write_bytes(b"wheel bytes")
    sdist.write_bytes(b"sdist bytes")

    private_index = "https://private.example/simple"
    public_index = "https://public.example/simple"
    monkeypatch.setenv("PUBLIC_INDEX_URL", public_index)

    commands: list[list[str]] = []

    def fake_download(command: list[str], *, check: bool) -> None:
        assert check is True
        assert command[command.index("--index-url") + 1] == private_index
        assert command[command.index("--extra-index-url") + 1] == public_index
        destination = Path(command[command.index("--dest") + 1])
        source = sdist if "--no-binary" in command else wheel
        (destination / source.name).write_bytes(source.read_bytes())
        commands.append(command)

    monkeypatch.setattr(module.subprocess, "run", fake_download)
    module.cmd_compare_published(
        argparse.Namespace(
            distribution="dotmac-release-catalog",
            version="0.1.0a1",
            index=private_index,
            dist=str(built),
        )
    )

    assert len(commands) == 2


def test_one_module_per_run() -> None:
    """Two releases in one dispatch would read as transactional when it is not:
    the second upload can fail with the first already public."""
    assert "type: choice" in _executable(WORKFLOW)
    # The rationale belongs in the file, and this asserts it is stated.
    assert "ONE MODULE PER RUN" in WORKFLOW.read_text(encoding="utf-8")


def test_composition_runs_before_the_tag_and_is_optional() -> None:
    """Level 2 in the release run itself, when a release completes a set.

    Ordering matters: the module is already published by then, so a failure
    cannot unpublish it — but the tag is this repository's assertion that the
    release is good, and writing it for a version whose SET does not compose
    would make the tag a lie. Hence composition, then tag.

    Optional matters too: the FIRST module of a set has nothing published to
    compose with, and a composition of one is just level 1 again.
    """
    verify = _executable(WORKFLOW).split("verify:", 1)[1]
    assert "Verify the published composition" in verify
    assert "if: inputs.compose_with != ''" in verify
    assert verify.index("Verify the published composition") < verify.index(
        "tag_module_release.py"
    )


def test_composition_requires_an_exact_published_kernel() -> None:
    """Without a pinned kernel the check proves the set against whatever pip
    resolves — which may not be the kernel anyone published."""
    verify = _executable(WORKFLOW).split("verify:", 1)[1]
    assert "compose_kernel" in verify
    assert "--kernel" in verify
    # The guard that refuses the half-specified case.
    assert "compose_with is set but compose_kernel is empty" in WORKFLOW.read_text(
        encoding="utf-8"
    )


def test_the_tag_message_is_canonical_evidence_not_free_text() -> None:
    """A hand-written NOTE can drift from what was actually verified; the tag
    message is instead exactly one line of `ModuleReleaseTagEvidence.v1`
    JSON, rendered by `render_module_release_tag_evidence` from the wheel
    `compare-published` just verified and this run's own id — never a
    composed-or-alone sentence a later edit could get wrong. (Composition
    detail lives in the dispatch inputs and the run's own logs, not in the
    tag: the canonical evidence identifies the verified WHEEL, not the set it
    was proved alongside.)"""
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "python scripts/tag_module_release.py" in source
    assert "--run-id" in source
    assert "--artifact-dir" in source
    verify = source.split("verify:", 1)[1]
    assert "installed and registered alone" not in verify
    assert "(${NOTE})" not in verify


def test_the_composition_check_cannot_publish_or_tag() -> None:
    """It runs after releases exist and only reports. A composition failure is
    repaired by a NEW release, never by mutating a published one."""
    composition = _executable(
        PROJECT_ROOT / ".github" / "workflows" / "verify-module-composition.yml"
    )
    assert "twine upload" not in composition
    assert "tag_module_release.py" not in composition
    assert "contents: write" not in composition
