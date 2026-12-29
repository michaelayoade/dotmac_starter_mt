"""D-2440, D-2441: a step changes its module's own table. The step is written out
as SQL text; no database is used. D-2444: seven steps say ``public`` before the
company's and the party's table; D-2473: two more, before the settings. D-2497:
what the gate could not read or found undeclared.
Written, never run.
"""

from __future__ import annotations

import importlib
from io import StringIO
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from dotmac_kernel.migrations.gate import run_gate
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER

from scripts.migration_steps import schema_faults, steps

ROOT = Path(__file__).resolve().parents[2]


def _written(package: str, step: str, way: str) -> str:
    said = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": said}
    )
    with Operations.context(context):
        getattr(importlib.import_module(f"{package}.migrations.versions.{step}"), way)()
    return said.getvalue()


@pytest.mark.parametrize("way", ["upgrade", "downgrade"])
@pytest.mark.parametrize(
    ("package", "step", "table"),
    [
        ("dotmac_payments", "pm_0012_ask_payer", "mod_payments.payment_intents"),
        ("dotmac_people", "pe_0025_suspension_hold", "mod_people.suspensions"),
    ],
)
def test_the_step_changes_its_modules_own_table(package, step, table, way) -> None:
    changed = [
        line.split()[2]
        for line in _written(package, step, way).splitlines()
        if line.startswith("ALTER TABLE")
    ]
    assert changed and set(changed) == {table}


@pytest.mark.parametrize(
    "package",
    [
        "collections",
        "expenses",
        "money-flows",
        "network-access",
        "services",
        "usage",
    ],
)
def test_these_modules_steps_leave_no_schema_out(package) -> None:
    """ex_0005, ex_0015, ex_0016, nac_0005, nac_0009, se_0004 and us_0004 did;
    so did cl_0005 and mf_0022 (D-2473)."""
    found = {
        folder: these
        for folder, these in steps(ROOT).items()
        if f"dotmac-{package}" in folder.parts
    }
    assert found, "the steps were not found"
    owners = [(o.db_schema, o.branch_label) for o in MIGRATION_OWNER_LEDGER]
    assert not schema_faults(ROOT, owners, found)


@pytest.mark.parametrize(
    ("package", "steps"),
    [
        # a function's name given as an argument; a table the manifest left out
        ("dotmac_integration", ("ig_0024_", "ig_0029_")),
        # its own SQL on the shared settings table
        ("dotmac_money_flows", ("mf_0022_",)),
    ],
)
def test_the_gate_reads_these_steps_and_finds_nothing(package, steps) -> None:
    held = importlib.import_module(package).__file__
    assert held is not None
    folder = Path(held).parent / "migrations/versions"
    report = run_gate(
        [importlib.import_module(f"{package}.manifest").module], [folder], bindings=()
    )
    read = {record.revision for record in report.revisions}
    assert all(any(name.startswith(step) for name in read) for step in steps)
    assert [v for v in report.violations if v.startswith(steps)] == []


def test_a_content_rule_is_made_and_removed_in_its_modules_schema() -> None:
    made, gone = (
        _written("dotmac_integration", "ig_0024_organisation_engine", way)
        for way in ("upgrade", "downgrade")
    )
    for name in ("guard_tenant_receipt_content", "guard_tenant_delivery_content"):
        function = f"FUNCTION mod_intg.{name}()"
        assert f"CREATE {function}\n" in made
        assert f"EXECUTE {function};" in made
        assert f"REVOKE ALL ON {function} FROM PUBLIC;" in made
        assert f"DROP {function};" in gone
