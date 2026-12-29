"""Structural boundary canaries for ``dotmac-durable-timers``."""

from __future__ import annotations

import ast
import inspect
import re
import tomllib
from dataclasses import fields
from pathlib import Path

import dotmac_durable_timers
import pytest
from dotmac_durable_timers import models, service
from dotmac_durable_timers.manifest import module
from dotmac_kernel.namespaces import (
    DURABLE_TIMERS_MIGRATION_OWNER,
    MIGRATION_OWNER_LEDGER,
)
from dotmac_kernel.planes import ModulePlane

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "packages/dotmac-durable-timers"
MODULE_ROOT = Path(inspect.getfile(service)).parent
MIGRATION = MODULE_ROOT / "migrations/versions/dt_0001_durable_timers.py"
JOB_STATES_MIGRATION = MODULE_ROOT / "migrations/versions/dt_0002_job_states.py"
TYPED_CLAIM_MIGRATION = MODULE_ROOT / "migrations/versions/dt_0003_typed_claim.py"
DEFINER_PIN_MIGRATION = MODULE_ROOT / "migrations/versions/dt_0004_definer_pg_temp.py"

# The composition roots, named so the canary below can state EXACTLY what each
# may do that the rest of the module may not:
#  - dispatch.py is a relay transport; like the kernel's own transports it
#    commits the failure record inside `deliver` before telling the relay to
#    retry, because the worker rolls back on raise;
#  - run.py is the process entrypoint: it alone reads the ambient clock;
#  - runtime.py holds the staff surface's single request clock read;
#  - probe.py is the health-probe command, which compares file ages to now.
COMMIT_ALLOWED = frozenset({"dispatch.py"})
CLOCK_ALLOWED = frozenset({"run.py", "runtime.py", "probe.py"})

# Due work is claimed in one place (ADR-0030 4a, amended 2026-12-22): only the
# functions below may lock a row and skip the locked ones.
LOCK_SKIP_FILE = "execution.py"
# yield_turn claims nothing: it moves wake-ups back and leaves held ones.
LOCK_SKIP_FUNCTIONS = frozenset(
    {"start_run", "renew_runs", "recover_expired", "yield_turn"}
)


def _lock_skip_problems(files: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for name, source in files.items():
        if name != LOCK_SKIP_FILE:
            if "skip_locked" in source or "SKIP LOCKED" in source:
                problems.append(f"{name}: locks and skips")
            continue
        if "SKIP LOCKED" in source:
            problems.append(f"{name}: raw SKIP LOCKED")
        tree = ast.parse(source)
        allowed: set[int] = set()
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in LOCK_SKIP_FUNCTIONS:
                allowed.update(id(child) for child in ast.walk(node))
        for node in ast.walk(tree):
            named = (
                isinstance(node, ast.keyword)
                and node.arg == "skip_locked"
                or isinstance(node, ast.Name)
                and node.id == "skip_locked"
                or isinstance(node, ast.Constant)
                and node.value == "skip_locked"
            )
            if named and id(node) not in allowed:
                problems.append(f"{name}: skip_locked outside {LOCK_SKIP_FUNCTIONS}")
    return problems


def _module_files() -> dict[str, str]:
    return {
        path.relative_to(MODULE_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(MODULE_ROOT.rglob("*.py"))
    }


def _module_source(exclude: frozenset[str] = frozenset()) -> str:
    # Exemptions are matched by path relative to the module root, not basename.
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(MODULE_ROOT.rglob("*.py"))
        if path.relative_to(MODULE_ROOT).as_posix() not in exclude
    )


def _clock_reads(source: str) -> set[str]:
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            rendered = f"{func.value.id}.{func.attr}"
            if rendered in {
                "date.today",
                "datetime.today",
                "datetime.now",
                "datetime.utcnow",
                "time.time",
            }:
                found.add(rendered)
    return found


def test_manifest_matches_the_permanent_namespace_allocation() -> None:
    assert DURABLE_TIMERS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.code == DURABLE_TIMERS_MIGRATION_OWNER.owner
    assert module.short_code == "timers"
    assert module.migration_prefix == DURABLE_TIMERS_MIGRATION_OWNER.prefix == "dt"
    assert module.migration_branch == DURABLE_TIMERS_MIGRATION_OWNER.branch_label
    assert models.SCHEMA == DURABLE_TIMERS_MIGRATION_OWNER.db_schema == "mod_timers"


def test_manifest_declares_both_selectable_planes_and_the_relay_prerequisite() -> None:
    assert module.tables == models.TENANT_TABLES
    assert module.platform_tables == models.PLATFORM_TABLES
    assert module.requires == (
        "module_database_roles.v1",
        "outbox_relay.v1",
        "outbox_typed_claim.v1",
        "outbox_kept_families.v1",
    )
    assert module.tenant_requires == (
        "tenant_scope_catalog.v1",
        "tenant_audit_log.v1",
    )
    assert {frozenset(planes) for planes in module.supported_plane_sets} == {
        frozenset((ModulePlane.TENANT,)),
        frozenset((ModulePlane.PLATFORM,)),
        frozenset((ModulePlane.TENANT, ModulePlane.PLATFORM)),
    }


def _declared_requires(path: Path) -> dict[str, tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        target = (
            node.target
            if isinstance(node, ast.AnnAssign)
            else node.targets[0]
            if isinstance(node, ast.Assign)
            else None
        )
        if isinstance(target, ast.Name) and target.id in {
            "COMMON_REQUIRES",
            "TENANT_REQUIRES",
            "PLATFORM_REQUIRES",
        }:
            assert node.value is not None
            found[target.id] = tuple(ast.literal_eval(node.value))
    return found


def test_migrations_declare_exactly_the_manifest_prerequisites() -> None:
    declared = [
        _declared_requires(path)
        for path in (
            MIGRATION,
            JOB_STATES_MIGRATION,
            TYPED_CLAIM_MIGRATION,
            DEFINER_PIN_MIGRATION,
            MODULE_ROOT / "migrations/versions/dt_0005_tasks.py",
            MODULE_ROOT / "migrations/versions/dt_0008_platform_runs.py",
        )
    ]

    def joined(key: str) -> tuple[str, ...]:
        return tuple(item for one in declared for item in one[key])

    assert joined("COMMON_REQUIRES") == module.requires
    assert joined("TENANT_REQUIRES") == module.tenant_requires
    assert joined("PLATFORM_REQUIRES") == module.platform_requires


def test_planes_are_declared_disjoint_and_never_cross_linked() -> None:
    assert module.tables and module.platform_tables
    assert not set(module.tables) & set(module.platform_tables)
    for model in models.ALL_MODELS:
        if model.__tablename__.startswith("platform_"):
            assert "tenant_id" not in model.__table__.c
        else:
            tenant = model.__table__.c["tenant_id"]
            assert tenant.nullable is False
        for foreign_key in model.__table__.foreign_keys:
            target = str(foreign_key.target_fullname)
            if model.__tablename__.startswith("platform_"):
                if target.startswith("mod_timers."):
                    assert target.startswith("mod_timers.platform_")
                assert not target.startswith("mod_timers.timers")
            else:
                assert not target.startswith("mod_timers.platform_")


def test_module_has_no_clock_due_scan_claim_loop_or_transaction_authority() -> None:
    assert _clock_reads(_module_source(CLOCK_ALLOWED)) == set()
    assert _module_source(CLOCK_ALLOWED) != _module_source()
    source = _module_source(COMMIT_ALLOWED)
    assert _lock_skip_problems(_module_files()) == []
    for forbidden in (
        "SessionLocal(",
        "sessionmaker(",
        ".commit(",
        ".rollback(",
    ):
        assert forbidden not in source
    # The exemptions are narrow: the transports still never claim or build a
    # session, and the entrypoint never builds one directly either (it goes
    # through the kernel's DatabaseRuntime).
    for forbidden in (
        "SessionLocal(",
        "sessionmaker(",
        "create_engine(",
        ".rollback(",
    ):
        assert forbidden not in _module_source()
    # The kernel's all-types entry points are never used (the `*_by_type`
    # spellings are the only legal ones; the opening parenthesis keeps them so).
    for forbidden in ("run_once(", "claim_batch("):
        assert forbidden not in _module_source()
    # The all-types kernel claim by name (the typed `claim_outbox_batch_by_type`
    # is the one legal spelling, and the boot role check must name it).
    assert not re.search(r"claim_outbox_batch(?!_by_type)", _module_source())
    assert not re.search(
        r"claim_platform_(outbox_)?batch(?!_by_type)",
        _module_source(COMMIT_ALLOWED),
    )
    # The attribute form (`worker.run_forever(...)`) is caught too. The runner's
    # own `JobRunner.run_forever` is the one legal receiver (`runner`).
    for node in ast.walk(ast.parse(_module_source())):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"run_once", "run_forever", "claim_batch"}
        ):
            receiver = node.func.value
            own_runner = (
                node.func.attr == "run_forever"
                and isinstance(receiver, ast.Name)
                and receiver.id in {"runner", "self"}
            )
            assert own_runner, ast.unparse(node)
    for node in ast.walk(ast.parse(_module_source())):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "dotmac_kernel.messaging"
        ):
            names = {alias.name for alias in node.names}
            assert not names & {"run_once", "run_forever", "claim_batch"}, names


@pytest.mark.parametrize(
    ("name", "planted"),
    (
        ("supervisor.py", "def take(q):\n    q.with_for_update(skip_locked=True)\n"),
        ("dispatch.py", 'SQL = "SELECT 1 FOR UPDATE SKIP LOCKED"\n'),
        ("execution.py", "def other(q):\n    q.with_for_update(skip_locked=True)\n"),
        ("execution.py", "q.with_for_update(skip_locked=True)\n"),
        ("execution.py", 'def start_run():\n    "FOR UPDATE SKIP LOCKED"\n'),
    ),
)
def test_the_claim_place_guard_catches_a_planted_case(name: str, planted: str) -> None:
    assert _lock_skip_problems({name: planted})
    inside = "def start_run(q):\n    q.with_for_update(skip_locked=True)\n"
    assert _lock_skip_problems({"execution.py": inside}) == []


def test_clock_guard_has_a_sensitivity_proof() -> None:
    assert _clock_reads("from datetime import datetime\ndatetime.now()") == {
        "datetime.now"
    }
    assert _clock_reads("import time\ntime.time()") == {"time.time"}


def test_no_product_vocabulary_or_native_status_enum_is_shipped() -> None:
    source = _module_source()
    for product_word in (
        "subscriber",
        "invoice",
        "collections_case",
        "support_ticket",
        "cx_handoff",
    ):
        assert product_word not in source
    assert "sqlalchemy.Enum" not in source
    assert "sa.Enum" not in source


def test_extraction_dossier_is_the_reconciled_product_first_contract() -> None:
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text("utf-8"))
    assert dossier["package"] == "dotmac-durable-timers"
    assert dossier["classification"] == "optional-module"
    assert dossier["status"] == "audit-complete"
    assert dossier["source_mode"] == "product-first"
    assert "dotmac_sub" in dossier["source_repositories"]
    assert dossier["contract_consumers"] == []
    assert "dotmac_sub" in dossier["candidate_consumers"]


def test_cancellation_and_source_evidence_match_the_accepted_contract() -> None:
    assert {outcome.value for outcome in service.CancelOutcome} == {
        "canceled",
        "already_fired",
        "nothing_scheduled",
        "stale",
    }
    assert [field.name for field in fields(service.CancelResult)] == [
        "outcome",
        "observed_generation",
        "current_generation",
    ]
    signature = inspect.signature(service.cancel_timer)
    observed = signature.parameters["observed_generation"]
    assert observed.default is inspect.Parameter.empty
    assert "expected_source_version" in {
        field.name for field in fields(service.TimerTrigger)
    }
    assert "expected_source_version" in {
        field.name for field in fields(service.AcceptanceResult)
    }


def test_package_root_exports_ports_not_orm_models() -> None:
    for private_model in (
        "Timer",
        "TimerAcceptance",
        "TimerRejection",
        "PlatformTimer",
        "PlatformTimerAcceptance",
        "PlatformTimerRejection",
    ):
        assert private_model not in dotmac_durable_timers.__all__
        assert not hasattr(dotmac_durable_timers, private_model)


def test_the_attribute_form_canary_has_a_sensitivity_proof() -> None:
    tree = ast.parse(
        "worker.run_forever(x)\nrelay.claim_batch(db)\nrunner.run_forever(s)"
    )
    hits = [
        ast.unparse(n)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in {"run_once", "run_forever", "claim_batch"}
    ]
    assert len(hits) == 3
