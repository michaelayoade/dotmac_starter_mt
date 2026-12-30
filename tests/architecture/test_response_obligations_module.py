"""Structural canaries for response obligations."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from dotmac_kernel.namespaces import (
    MIGRATION_OWNER_LEDGER,
    RESPONSE_OBLIGATIONS_MIGRATION_OWNER,
)
from dotmac_response_obligations import models, service
from dotmac_response_obligations.manifest import module

from tests.architecture.module_lineage import (
    assigned,
    created_tables,
    lineage,
    required,
    unprotected,
)

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/ro_0001_response_obligations.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_manifest_and_secure_plane_are_exact() -> None:
    assert RESPONSE_OBLIGATIONS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert (
        module.code,
        module.short_code,
        module.migration_prefix,
        module.db_schema,
    ) == ("response_obligations", "sla", "ro", "mod_sla")
    assert tuple(module.tables) == (
        "sla_policies",
        "sla_policy_stops",
        "sla_targets",
        "sla_clocks",
        "sla_clock_pauses",
        "sla_observations",
    )
    assert tuple(module.platform_tables) == ()
    for name in module.tables:
        table = models.metadata_table(name)
        assert table.schema == "mod_sla"
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques


def test_the_module_owns_a_clock_and_nothing_it_measures() -> None:
    """`subject_reference` is opaque. The moment a ticket, conversation or work
    order column appears here, three domains stop being able to share it."""
    forbidden = {
        "ticket_id",
        "conversation_id",
        "work_order_id",
        "agent_reference",
        "queue_id",
        "message_body",
        "customer_id",
    }
    columns = {
        column.name
        for name in module.tables
        for column in models.metadata_table(name).columns
    }
    assert not columns & forbidden
    assert "subject_reference" in columns


def test_the_escalation_decision_stays_with_its_owner() -> None:
    """`dotmac-operational-escalations` owns whether a breach should escalate,
    under which policy version, at what level and who answered — for tickets,
    outages and inboxes alike. An observation with a status here would be a
    second answer with no reconciliation path."""
    observations = models.metadata_table("sla_observations")
    names = {column.name for column in observations.columns}
    assert "status" not in names
    assert not names & {"acknowledged_at", "resolved_at", "acknowledged_by"}
    # The consequence leaves as a request the assembly forwards, and this
    # module never reaches the escalation owner itself.
    source = (ROOT / "service.py").read_text(encoding="utf-8")
    assert "EscalationRequested(" in source
    assert "operational_escalations" not in source.replace("`", "")


def test_service_is_flush_only_and_package_independent() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"commit", "rollback"}
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name == "app" or name.startswith("app."):
                    offenders.append(name)
                if name.startswith("dotmac_") and not name.startswith(
                    ("dotmac_response_obligations", "dotmac_kernel")
                ):
                    offenders.append(name)
    assert not offenders


def test_the_migrations_declare_the_whole_forced_rls_plane() -> None:
    chain = lineage(MIGRATION.parent)
    source = chain[0]
    assert assigned(source, "revision") == "ro_0001_response_obligations"
    assert assigned(source, "down_revision") is None
    assert assigned(source, "branch_labels") == ("response_obligations",)
    assert all(len(str(assigned(s, "revision"))) <= 32 for s in chain)
    assert required(chain) == set(module.requires)
    assert set(assigned(source, "_TENANT_TABLES")) | created_tables(chain) == set(
        module.tables
    )
    for table in module.tables:
        assert unprotected(chain, "mod_sla", table) == [], table
    assert "CREATE TRIGGER sla_observations_append_only" in source


def test_the_migration_vocabularies_match_the_python_enums() -> None:
    from dotmac_response_obligations.contracts import (
        ClockStatus,
        ObligationKind,
        ObservationKind,
        PauseReason,
    )

    root, rework = lineage(MIGRATION.parent)[:2]
    for name, enum_type in (
        ("_KINDS", ObligationKind),
        ("_PAUSE_REASONS", PauseReason),
        ("_OBSERVATIONS", ObservationKind),
    ):
        assert assigned(root, name) == tuple(m.value for m in enum_type), name
    # ro_0002 added ENDED, and freed the pause reason to any stored code.
    old = assigned(rework, "_OLD_STATUSES")
    assert old == assigned(root, "_CLOCK_STATUSES")
    assert (*old, "ENDED") == tuple(m.value for m in ClockStatus)
    assert '"ck_sla_clock_pauses_reason"' in rework


def test_one_live_target_per_match_is_actually_enforced() -> None:
    """PostgreSQL permits many NULLs in a UNIQUE, so the empty columns of a
    default row must be folded to a value or the rule is not a rule at all."""
    table = models.metadata_table("sla_targets")
    index = next(i for i in table.indexes if i.name == "uq_sla_targets_live_match")
    assert index.unique
    assert str(index.dialect_options["postgresql"]["where"]) == "active"
    assert [str(e) for e in index.expressions][-2:] == [
        "coalesce(list_code, '')",
        "coalesce(match_ref, '')",
    ]


def test_a_subject_cannot_hold_two_live_clocks_of_one_kind() -> None:
    table = models.metadata_table("sla_clocks")
    index = next(
        i for i in table.indexes if i.name == "uq_sla_clocks_live_subject_kind"
    )
    assert index.unique
    assert str(index.dialect_options["postgresql"]["where"]) == (
        "status IN ('RUNNING', 'PAUSED')"
    )


def test_the_sweep_reads_an_index_not_the_table() -> None:
    """A periodic full-table rescan is the thing durable timers exist to avoid;
    the ordering column must be indexed with the status it filters on."""
    table = models.metadata_table("sla_clocks")
    index = next(i for i in table.indexes if i.name == "ix_sla_clocks_next_check")
    assert [column.name for column in index.columns][:2] == [
        "tenant_id",
        "next_check_at",
    ]
    source = (ROOT / "service.py").read_text(encoding="utf-8")
    reader = source[source.index("def run_due(") :]
    reader = reader[: reader.index("\ndef ", 1)]
    for needle in (
        "order_by(ResponseClock.next_check_at",
        ".limit(limit)",
        "skip_locked=True",
    ):
        assert needle in reader, needle


def test_the_promised_alerts_are_declared_and_enqueued() -> None:
    declared = set(module.outbox_event_types)
    assert declared == {
        "response_obligations.obligation_at_risk.v1",
        "response_obligations.obligation_breached.v1",
    }
    source = (ROOT / "service.py").read_text(encoding="utf-8")
    # Events go through the application's port, never straight to the kernel.
    assert "obligation_ports().events.emit(" in source
    assert "enqueue_event" not in source
    for code in declared:
        assert f'"{code}"' in source, code


def test_lineage_passes_the_composed_migration_gate() -> None:
    from dotmac_kernel.migrations.gate import run_gate

    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

    report = run_gate(
        [module],
        [
            REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
            REPO_ROOT / "alembic/versions",
            MIGRATION.parent,
        ],
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
    )
    assert report.ok, report.violations
