"""Manifest declarations must be unique, referenced, and consumed.

The module control-plane directive's governance list requires CI to fail when
"a permission, flag, setting, audit action, or entity code is undeclared" and
when "a declaration has no consumer". This file covers the two declaration
kinds that exist today — `ModuleManifest`/`FeatureManifest.permissions` and
`.audit_actions` — from both ends:

- **Undeclared reference fails.** A route requiring a permission code no module
  declares fails the BOOT (`create_app`); an audit event written with an action
  no module declares fails the WRITE (`write_audit_event`).
- **Unconsumed declaration fails.** A declared code that nothing anywhere reads
  is a dead control, exactly like an orphan `SettingSpec` — the scan below is
  `test_no_orphan_settings.py`'s, applied to the two new catalogues. Read that
  file first; this one deliberately mirrors its shape, its exclusion reasoning,
  and its shrink-only allowlist rule.
- **Two owners fails.** A code declared by two modules has no single owner, so
  both catalogues refuse to build.

The allowlists start EMPTY and may only shrink: a newly-declared code with no
consumer must fail the build immediately rather than accumulate here.
"""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
from uuid import uuid4

import pytest
from dotmac_kernel import (
    AuditActionRegistry,
    DuplicateAuditActionError,
    DuplicatePermissionError,
    FeatureManifest,
    PermissionCatalogue,
    PermissionSpec,
    ProductAssemblySpec,
    UndeclaredAuditActionError,
    UndeclaredPermissionError,
    create_app,
    install_audit_actions,
    install_permissions,
    load_manifests,
    write_audit_event,
)
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.deps import require_permission, require_tenant
from dotmac_kernel.models import Base, Party
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.setting_domains import (
    DuplicateSettingDomainError,
    SettingDomainRegistry,
    UndeclaredSettingDomainError,
    install_setting_domains,
)
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import all_specs, upsert_by_key
from dotmac_kernel.status_vocabulary import (
    DuplicateStatusVocabularyError,
    StatusState,
    StatusVocabularyRegistry,
    StatusVocabularySpec,
    UndeclaredStatusError,
)
from dotmac_kernel.templating import install_surface_globals
from dotmac_kernel.testing import create_test_engine, isolated_session
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import APIRouter, Depends

from app.features import FEATURE_MODULES

#: Test assemblies declare the development policy explicitly: the kernel
#: refuses to build without one, and a fallback would be the inherited
#: exposure `api_documentation` exists to end.
_DOCS_POLICY = api_documentation_policy("development")

# The declaration sites themselves are not "consumers" — excluding them is what
# makes the orphan scan meaningful at all, since every code trivially appears in
# the feature.py that declares it (same reasoning as `test_no_orphan_settings`'s
# `_EXCLUDED_DIR_PREFIX`).
_EXCLUDED_SUFFIX = "/feature.py"
# The two catalogue modules implement the MECHANISM and name real codes in their
# docstrings as examples; that is prose, not consumption (mirrors that test's
# `_EXCLUDED_FILE` for `settings_resolver.py`).
_EXCLUDED_FILES = {
    "dotmac_kernel/permissions.py",
    "dotmac_kernel/audit_actions.py",
    "dotmac_kernel/setting_domains.py",
}


def _public_tables():
    """Only host tables are needed to prove declaration refusal paths."""
    return tuple(table for table in Base.metadata.tables.values() if not table.schema)


# Burn-down allowlists — do NOT add without a task/plan reference in the
# comment; a new orphan should get a real consumer instead. Both EMPTY as of the
# step-3 (F2) change that introduced them.
_ALLOWED_ORPHAN_PERMISSIONS: set[str] = set()
_ALLOWED_ORPHAN_AUDIT_ACTIONS: set[str] = set()


def _repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[2]


def _consumer_corpus() -> str:
    """Every `.py` under the assembly and the kernel package, minus the
    declaration sites and the catalogue mechanics."""
    root = _repo_root()
    trees = (
        (root / "app", "app"),
        (root / "packages/dotmac-kernel/src/dotmac_kernel", "dotmac_kernel"),
    )
    chunks: list[str] = []
    for scan_dir, prefix in trees:
        for path in scan_dir.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            rel = f"{prefix}/" + str(path.relative_to(scan_dir)).replace("\\", "/")
            if rel.endswith(_EXCLUDED_SUFFIX) or rel in _EXCLUDED_FILES:
                continue
            try:
                chunks.append(path.read_text(encoding="utf-8"))
            except OSError:
                continue
    return "\n".join(chunks)


def _orphans(codes: set[str]) -> set[str]:
    corpus = _consumer_corpus()
    return {c for c in codes if f'"{c}"' not in corpus and f"'{c}'" not in corpus}


def _assembly_manifests() -> list[FeatureManifest]:
    return load_manifests(FEATURE_MODULES)


def _declared_setting_domains(*, with_kernel: bool = True) -> set[str]:
    """Domains declared by the assembly's features AND its installed modules
    (a module such as template-studio owns its own setting domain)."""
    from dotmac_kernel.setting_domains import KERNEL_OWNED_DOMAINS

    from app.assembly import assembly

    return {
        *(str(d) for d in KERNEL_OWNED_DOMAINS if with_kernel),  # the kernel's own
        *(
            str(d)
            for m in (*_assembly_manifests(), *assembly.modules)
            for d in getattr(m, "setting_domains", ())
        ),
    }


def _restore_process_declarations() -> None:
    """`create_app` installs the PROCESS-active catalogues and surface globals.
    A test that boots a synthetic assembly must put the real ones back, or it
    leaks a truncated catalogue into whatever runs next."""
    manifests = _assembly_manifests()
    install_permissions(PermissionCatalogue.from_manifests(manifests))
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    install_setting_domains(SettingDomainRegistry.from_manifests(manifests))
    install_surface_globals(manifests, disabled=set(), web_enabled=True)


# ── The real assembly is coherent (positive control) ────────────────────────


def test_assembly_declarations_build_and_are_owned() -> None:
    manifests = _assembly_manifests()
    catalogue = PermissionCatalogue.from_manifests(manifests)
    registry = AuditActionRegistry.from_manifests(manifests)
    assert catalogue.codes(), "the assembly declares no permissions at all"
    assert registry.actions(), "the assembly declares no audit actions at all"
    for code in catalogue.codes():
        assert catalogue.owner(code), code
    for action in registry.actions():
        assert registry.owner(action), action
    domains = SettingDomainRegistry.from_manifests(manifests)
    assert domains.domains(), "the assembly declares no setting domains at all"
    for domain in domains.domains():
        assert domains.owner(domain), domain


# ── Two owners is a conflict, not a merge ───────────────────────────────────


def test_two_modules_declaring_the_same_permission_code_fails() -> None:
    with pytest.raises(DuplicatePermissionError):
        PermissionCatalogue.from_manifests(
            [
                FeatureManifest(name="a", permissions=[PermissionSpec(code="x.read")]),
                FeatureManifest(name="b", permissions=[PermissionSpec(code="x.read")]),
            ]
        )


def test_two_modules_declaring_the_same_audit_action_fails() -> None:
    with pytest.raises(DuplicateAuditActionError):
        AuditActionRegistry.from_manifests(
            [
                FeatureManifest(name="a", audit_actions=["x.happened"]),
                FeatureManifest(name="b", audit_actions=["x.happened"]),
            ]
        )


def test_two_modules_declaring_the_same_setting_domain_fails() -> None:
    with pytest.raises(DuplicateSettingDomainError):
        SettingDomainRegistry.from_manifests(
            [
                FeatureManifest(name="a", setting_domains=["shared"]),
                FeatureManifest(name="b", setting_domains=["shared"]),
            ]
        )


# ── An undeclared REFERENCE fails ───────────────────────────────────────────


def test_a_route_requiring_an_undeclared_permission_fails_the_boot() -> None:
    """The whole point of boot-time validation: a code nothing declares must
    stop `create_app`, not wait for the first request to that route."""
    router = APIRouter(prefix="/ghost", dependencies=[Depends(require_tenant)])

    @router.get("/thing")
    def _thing(_: Party = Depends(require_permission("ghost.read"))) -> dict:
        return {}

    module = FeatureManifest(name="ghost", routers=[router])
    try:
        with pytest.raises(UndeclaredPermissionError) as exc:
            create_app(
                ProductAssemblySpec(
                    api_documentation=_DOCS_POLICY,
                    name="ghost-assembly",
                    modules=[module],
                )
            )
        assert "ghost.read" in str(exc.value)
    finally:
        _restore_process_declarations()


def test_the_same_route_boots_once_its_module_declares_the_code() -> None:
    """Companion to the test above — proves the failure is about the DECLARATION
    and not about the route shape."""
    router = APIRouter(prefix="/ghost", dependencies=[Depends(require_tenant)])

    @router.get("/thing")
    def _thing(_: Party = Depends(require_permission("ghost.read"))) -> dict:
        return {}

    module = FeatureManifest(
        name="ghost",
        routers=[router],
        permissions=[PermissionSpec(code="ghost.read")],
    )
    try:
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY, name="ghost-assembly", modules=[module]
            )
        )
    finally:
        _restore_process_declarations()


def test_an_audit_event_with_an_undeclared_action_fails() -> None:
    install_audit_actions(
        AuditActionRegistry.from_manifests(
            [FeatureManifest(name="probe", audit_actions=["probe.declared"])]
        )
    )
    try:
        engine = create_test_engine(tables=_public_tables())
        with isolated_session(engine) as db:
            with pytest.raises(UndeclaredAuditActionError) as exc:
                write_audit_event(
                    db,
                    tenant_id=uuid4(),
                    actor_party_id=None,
                    actor_type="system",
                    action="probe.undeclared",
                    entity_type="probe",
                )
            assert "probe.undeclared" in str(exc.value)
        engine.dispose()
    finally:
        _restore_process_declarations()


def test_a_setting_write_to_an_undeclared_domain_fails() -> None:
    install_setting_domains(
        SettingDomainRegistry.from_manifests(
            [FeatureManifest(name="probe", setting_domains=["probe"])]
        )
    )
    try:
        engine = create_test_engine(tables=_public_tables())
        with isolated_session(engine) as db:
            with pytest.raises(UndeclaredSettingDomainError) as exc:
                upsert_by_key(
                    db, SettingDomain("ghost"), "anything", "x", tenant_id=uuid4()
                )
            assert "ghost" in str(exc.value)
        engine.dispose()
    finally:
        _restore_process_declarations()


# ── An unconsumed DECLARATION fails ─────────────────────────────────────────


def test_no_orphan_permission_declarations() -> None:
    codes = {
        spec.code for m in _assembly_manifests() for spec in m.permissions
    } - _ALLOWED_ORPHAN_PERMISSIONS
    orphans = _orphans(codes)
    assert not orphans, (
        "Declared permission code(s) with no consumer (dead declaration): "
        f"{sorted(orphans)}. Reference each from a real guard "
        '(`Depends(require_permission("<code>"))`) outside the declaring '
        "feature.py, or drop it from the manifest. Do not add to "
        "_ALLOWED_ORPHAN_PERMISSIONS."
    )


def test_no_orphan_audit_action_declarations() -> None:
    # Include the Kernel-owned manifest composed by the installed registry.
    actions = (
        set(AuditActionRegistry.from_manifests(_assembly_manifests()).actions())
        - _ALLOWED_ORPHAN_AUDIT_ACTIONS
    )
    orphans = _orphans(actions)
    assert not orphans, (
        "Declared audit action(s) with no consumer (dead declaration): "
        f"{sorted(orphans)}. Write each one from a real "
        '`write_audit_event(..., action="<action>")` call outside the '
        "declaring feature.py, or drop it from the manifest. Do not add to "
        "_ALLOWED_ORPHAN_AUDIT_ACTIONS."
    )


def _domains_the_real_assembly_registers() -> set[str]:
    """Measured in a fresh interpreter: the registry is process-global, so in
    this one it also holds whatever any earlier test imported, and the answer
    would depend on the order the tests ran in."""
    code = (
        "import app.assembly\n"
        "from dotmac_kernel.settings_resolver import all_specs\n"
        "print('\\n'.join(sorted({str(s.domain) for s in all_specs()})))\n"
    )
    done = subprocess.run(  # noqa: S603 -- this interpreter, a literal program
        [sys.executable, "-c", code],
        cwd=pathlib.Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(done.stdout.split())


def test_every_registered_spec_names_a_declared_domain() -> None:
    """The counterpart of the orphan scan, and the reason `create_app` does not
    perform this check itself: the spec registry is process-global while a
    domain registry belongs to ONE assembly, so this belongs in CI over the
    real assembly rather than at every boot."""
    declared = _declared_setting_domains()
    registered = _domains_the_real_assembly_registers()
    assert registered, "the assembly registered no setting at all"
    undeclared = sorted(registered - declared)
    assert not undeclared, (
        f"Registered setting spec(s) name undeclared domain(s): {undeclared}. "
        "Declare each on the owning module's manifest (`setting_domains=(...)`)."
    )


def _domains_contributed_settings_name() -> set[str]:
    """A module may declare a domain whose settings are registered only when
    another module contributes to its extension point (``files`` has one set of
    rows per contributed file use). Scanning the spec registry alone reported
    that as an orphan unless some earlier test had booted a contributor, so run
    the same ``on_install`` hooks boot runs, over every package's manifest. In a
    subprocess: the registry is process-global and these rows are not ours."""
    code = (
        "import importlib, pathlib\n"
        "from dotmac_kernel.settings_resolver import all_specs\n"
        "found = [importlib.import_module(p.parent.name + '.manifest')\n"
        "         for p in sorted(pathlib.Path('packages').glob("
        "'*/src/*/manifest.py'))]\n"
        "modules = [m.module for m in found if hasattr(m, 'module')]\n"
        "for point in (p for m in modules for p in m.extension_points):\n"
        "    entries = tuple(c.entry for m in modules\n"
        "        for c in m.contributions if c.point == point.name)\n"
        # Nothing contributed derives no setting; a point only an application
        # answers (the imports host) refuses to start without it.
        "    if point.on_install is not None and entries:\n"
        "        point.on_install(entries)\n"
        "print('\\n'.join(sorted({str(s.domain) for s in all_specs()})))\n"
    )
    done = subprocess.run(  # noqa: S603 -- this interpreter, a literal program
        [sys.executable, "-c", code],
        cwd=pathlib.Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(done.stdout.split())


def _orphan_domains(declared: set[str]) -> list[str]:
    used = {str(spec.domain) for spec in all_specs()}
    return sorted(declared - used - _domains_contributed_settings_name())


def test_a_domain_nothing_registers_or_contributes_is_still_an_orphan() -> None:
    """The planted case for ``_domains_contributed_settings_name``."""
    assert _orphan_domains({"files", "planted_domain"}) == ["planted_domain"]


def test_no_orphan_setting_domain_declarations() -> None:
    """A declared domain with no registered spec naming it.

    Checked structurally against `all_specs()` rather than by text scan: a
    domain name like "auth" or "display" appears all over the corpus as an
    unrelated string, so a grep would pass for a domain nothing declares a
    setting in.
    """
    declared = _declared_setting_domains(with_kernel=False)
    orphans = _orphan_domains(declared)
    assert not orphans, (
        f"Declared setting domain(s) with no registered spec: {orphans}. "
        "Register a `SettingSpec` naming each, or drop it from the manifest."
    )


def test_orphan_scan_detects_a_planted_orphan() -> None:
    """Sensitivity check for the two scans above — a code nothing mentions must
    be reported (mirrors `test_contract_comparison_detects_drift`)."""
    assert _orphans({"nobody.reads.this.code"}) == {"nobody.reads.this.code"}
    assert _orphans({"platform.tenant.create"}) == set()  # a genuinely consumed action


def test_orphan_allowlists_are_accurate() -> None:
    # Shrink-only companions: once an allowlisted code is wired (or removed from
    # a manifest), it must be deleted from the allowlist so the list trends
    # toward empty instead of accumulating stale exceptions.
    manifests = _assembly_manifests()
    permission_codes = {spec.code for m in manifests for spec in m.permissions}
    action_codes = set(AuditActionRegistry.from_manifests(manifests).actions())
    stale_permissions = _ALLOWED_ORPHAN_PERMISSIONS - _orphans(permission_codes)
    stale_actions = _ALLOWED_ORPHAN_AUDIT_ACTIONS - _orphans(action_codes)
    assert not stale_permissions, sorted(stale_permissions)
    assert not stale_actions, sorted(stale_actions)


def test_kernel_audit_declaration_requires_a_real_consumer(monkeypatch) -> None:
    registry = AuditActionRegistry.from_manifests(_assembly_manifests())
    assert registry.owner("identity.history_imported") == "kernel"
    corpus = _consumer_corpus()
    monkeypatch.setattr(
        f"{__name__}._consumer_corpus",
        lambda: corpus.replace("identity.history_imported", "missing_kernel_consumer"),
    )
    with pytest.raises(AssertionError, match=r"identity\.history_imported"):
        test_no_orphan_audit_action_declarations()


# ── Status vocabularies (rule 12): unique, referenced, consumed ─────────────


def _status_spec(code: str = "probe.state") -> StatusVocabularySpec:
    return StatusVocabularySpec(
        code,
        (StatusState("ok", LocalizedText("probe.ok", "Fine"), "positive"),),
    )


def test_two_modules_declaring_the_same_status_vocabulary_fails() -> None:
    with pytest.raises(DuplicateStatusVocabularyError):
        StatusVocabularyRegistry([("a", _status_spec()), ("b", _status_spec())])


def test_rendering_an_undeclared_status_fails() -> None:
    registry = StatusVocabularyRegistry([("a", _status_spec())])
    with pytest.raises(UndeclaredStatusError):
        registry.present("probe.state", "mystery")


def _declared_status_vocabulary_codes() -> set[str]:
    """Every `StatusVocabularySpec(code=...)` literal under `packages/*/src`.

    Derived from the source tree rather than listed, so a new module's
    vocabulary is in scope the day it is written (rule 25).
    """
    codes: set[str] = set()
    for path in (_repo_root() / "packages").glob("*/src/**/*.py"):
        if "status_vocabulary.py" == path.name or "__pycache__" in path.parts:
            continue
        codes |= _status_codes_in_source(path.read_text(encoding="utf-8"))
    return codes


def _status_codes_in_source(source: str) -> set[str]:
    codes: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            == "StatusVocabularySpec"
        ):
            continue
        first = node.args[0] if node.args else None
        for keyword in node.keywords:
            if keyword.arg == "code":
                first = keyword.value
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            codes.add(first.value)
        else:
            # A constant or computed code would hide a declaration from the
            # orphan check, so it is refused rather than skipped.
            raise AssertionError(
                "StatusVocabularySpec code must be a string literal so the "
                f"orphan check can see it (line {node.lineno})"
            )
    return codes


def _status_consumer_corpus() -> str:
    """Templates and Python that can ask `status_of`/`present` for a code.

    `_consumer_corpus` reads only `.py` under `app` and the kernel, but a status
    vocabulary's consumer is a TEMPLATE inside the owning package, so this
    corpus is its own.
    """
    root = _repo_root()
    chunks: list[str] = []
    for pattern in (
        "packages/*/src/**/templates/**/*.html",
        "app/**/*.html",
        "templates/**/*.html",
        "app/**/*.py",
    ):
        for path in root.glob(pattern):
            chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def _status_orphans(codes: set[str], corpus: str) -> set[str]:
    return {
        code
        for code in codes
        if not re.search(
            r"(?:status_of|present)\(\s*[\"']" + re.escape(code) + r"[\"']", corpus
        )
    }


def test_no_orphan_status_vocabulary_declarations() -> None:
    """Real extent, derived. It may be empty until a module declares one."""
    codes = _declared_status_vocabulary_codes()
    orphans = _status_orphans(codes, _status_consumer_corpus())
    assert not orphans, (
        f"status vocabularies declared but never asked for: {sorted(orphans)}. "
        "A declaration with no consumer is a dead control (rule 12)."
    )


def test_status_declaration_scan_finds_a_planted_declaration() -> None:
    planted = (
        "from dotmac_kernel.status_vocabulary import StatusVocabularySpec\n"
        "A = StatusVocabularySpec('planted.one', ())\n"
        "B = StatusVocabularySpec(code='planted.two', states=())\n"
        "C = unrelated('not.a.spec')\n"
    )
    assert _status_codes_in_source(planted) == {"planted.one", "planted.two"}


def test_a_non_literal_status_vocabulary_code_is_refused() -> None:
    planted = "CODE = 'planted.const'\nA = StatusVocabularySpec(code=CODE, states=())\n"
    with pytest.raises(AssertionError, match="string literal"):
        _status_codes_in_source(planted)
    with pytest.raises(AssertionError, match="string literal"):
        _status_codes_in_source("A = StatusVocabularySpec(CODE, ())\n")


def test_status_orphan_scan_detects_a_planted_orphan() -> None:
    corpus = _status_consumer_corpus()
    assert _status_orphans({"nobody.asks.for.this"}, corpus) == {"nobody.asks.for.this"}
    consumed = corpus + "\n{% set o = status_of('planted.one', x) %}"
    assert _status_orphans({"planted.one"}, consumed) == set()
    assert _status_orphans({"planted.one"}, corpus) == {"planted.one"}
