"""The composed migration gate (ADR-0006 D1, item 6).

Every rejection D1 names gets its own test, built from real revision files
written into a tmp version location — the gate is a static scanner, so a
fixture directory exercises exactly the production code path with no mocking.

Two rules this file holds itself to:

- **The reference assembly must PASS.** `test_the_real_repo_composes` runs the
  gate over this repo's own `alembic.ini`. A gate that rejects the existing
  composition is not a gate, it is a bug.
- **Every rejection must be red-sensitive.** Each test asserts on the specific
  violation text, so neutering the corresponding production check turns that
  test red rather than leaving it vacuously green. The neutering runs are
  recorded in the D1 commit message.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.migrations import gate
from dotmac_kernel.migrations.gate import (
    run_gate,
    scan_revision_file,
    version_locations_from_ini,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.namespaces import (
    HOST_MIGRATION_OWNERS,
    DuplicateMigrationPrefixError,
    DuplicateSchemaError,
    MigrationOwner,
    NamespaceRegistry,
    module_schema,
)
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.prerequisites import PrerequisiteBinding, PrerequisiteSpec

from app.assembly import assembly
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

REPO_ROOT = Path(__file__).resolve().parents[2]

BILLING_OWNER = MigrationOwner(
    owner="billing",
    prefix="bl",
    branch_label="billing",
    db_schema=module_schema("bill"),
)
LEDGER = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)

BILLING_MANIFEST = ModuleManifest(
    code="billing",
    version="1.0.0",
    short_code="bill",
    migration_prefix="bl",
    migration_branch="billing",
    tables=("invoices",),
)

# A module the ledger will never carry. `billing` used to serve this purpose
# and stopped the moment Billing was actually allocated: the unallocated-owner
# test then handed the gate a module that WAS allocated, so it no longer
# exercised the fault it exists to prove. A fixture that doubles as a plausible
# domain name has an expiry date, so this one is unmistakably fictional.
NEVER_ALLOCATED_MANIFEST = ModuleManifest(
    code="never_allocated",
    version="1.0.0",
    short_code="neverallocated",
    migration_prefix="zz",
    migration_branch="never_allocated",
    tables=("invoices",),
)


def _write(
    location: Path,
    name: str,
    *,
    revision: str,
    down_revision: str | None = None,
    branch_labels: tuple[str, ...] | None = None,
    depends_on: str | None = None,
    body: str = "    pass",
    extra: str = "",
) -> Path:
    location.mkdir(parents=True, exist_ok=True)
    path = location / f"{name}.py"
    path.write_text(
        "from alembic import op\n\n"
        f"revision = {revision!r}\n"
        f"down_revision = {down_revision!r}\n"
        f"branch_labels = {branch_labels!r}\n"
        f"depends_on = {depends_on!r}\n\n\n"
        "def upgrade() -> None:\n"
        f"{body}\n\n\n"
        "def downgrade() -> None:\n"
        "    pass\n"
        f"{extra}",
        encoding="utf-8",
    )
    return path


def _billing_root(location: Path, **kwargs: object) -> Path:
    defaults: dict[str, object] = {
        "revision": "bl_0001_invoices",
        "down_revision": None,
        "branch_labels": ("billing",),
        "body": '    op.create_table("invoices", schema="mod_bill")',
    }
    defaults.update(kwargs)
    return _write(location, "bl_0001_invoices", **defaults)  # type: ignore[arg-type]


def _gate(*locations: Path):
    return run_gate(
        [BILLING_MANIFEST],
        list(locations),
        registry=NamespaceRegistry.from_manifests([BILLING_MANIFEST], ledger=LEDGER),
    )


def _messages(report) -> str:
    return "\n".join(report.violations)


# ── The reference assembly passes ───────────────────────────────────────────


def test_the_real_repo_composes() -> None:
    """The repo's OWN composition — kernel (`0001`…`0029`), assembly
    (`a001`…`a004`), and the installed MODULE lineages (`ts_0001`…`ts_0005`,
    `tk_0001`) — must pass. The two host lineages are grandfathered (legacy
    revision-id format, tables in `public`); `template_studio` gets the strict
    rules.

    Gated from `assembly.modules`, the composition the app actually boots, NOT
    from `load_manifests(FEATURE_MODULES)`: that narrower set omits installed
    modules, so a module's branch label would be unattributable and the gate
    would be checking something other than what ships."""
    locations = version_locations_from_ini(REPO_ROOT / "alembic.ini")
    report = run_gate(
        assembly.modules,
        locations,
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        module_planes=assembly.module_planes,
    )
    assert report.ok, report.render()
    # Non-vacuity: a gate that walked an empty set would pass silently. Bump
    # this deliberately when a lineage gains a revision.
    #
    # 32 -> 33 in a68: `0026_platform_audit_log` on the kernel lineage.
    # 33 -> 34 in a90: `0027_machine_credential` on the kernel lineage.
    # 34 -> 35 (unreleased): `0028_machine_attribution` on the kernel lineage.
    # 35 -> 36 (unreleased): `0029_audit_history_shape` on the kernel lineage.
    # 36 -> 37: `ts_0003_tenant_audit`, the DDL-free tenant-audit prerequisite
    # assertion on the installed Template Studio lineage. Learning is not
    # installed in this reference assembly and adds no revision here.
    # 37 -> 38 (unreleased): `0030_credential_tenant_key` on the kernel lineage.
    # The "deliberately" is the point — this number is not maintenance overhead,
    # it is the reason a migration cannot be added without somebody noticing.
    # 38 -> 39 (unreleased): `0031_rate_limit_buckets` on the kernel lineage.
    # 39 -> 40 (unreleased): `ts_0004_html_body` on the Template Studio lineage.
    # 40 -> 41 (unreleased): `ts_0005_layout_slug` on the Template Studio lineage.
    # 41 -> 42 (unreleased): `0032_communication_dispatches` on the kernel lineage.
    # 42 -> 43 (unreleased): `0033_receipts_append_only` on the kernel lineage.
    # 43 -> 44 (unreleased): `0034_receipts_platform_ro` on the kernel lineage.
    # 44 -> 45 (unreleased): `0035_outbox_typed_claim` on the kernel lineage.
    # 45 -> 46 (unreleased): `0036_typed_claim_grant` on the kernel lineage.
    # 46 -> 47 (unreleased): `0037_definer_search_path_pg_temp` on the kernel lineage.
    # 47 -> 48 (unreleased): `tk_0002_ticket_core` on the Ticketing lineage (it
    # was installed but not yet counted in this assembly).
    # 48 -> 51 (unreleased): `tk_0003_idempotency_ledger`, `tk_0004_tenant_audit`
    # and `tk_0005_outbox_relay`, DDL-free prerequisite assertions on Ticketing.
    # Customers is not installed in this reference assembly and adds none here.
    # 51 -> 49: `tk_0004` and `tk_0005` removed unpublished (recorder port).
    # 49 -> 54 (unreleased): `tk_0006` to `tk_0010` on the installed Ticketing
    # lineage (T0: categories, reasons and settings, people, links and relations,
    # mentions, confirmations).
    # 54 -> 55 (unreleased): `tk_0011_close_count`.
    # 55 -> 56 (unreleased): `tk_0012_quiet_numbers_settled`.
    # 56 -> 57 (unreleased): `tk_0013_settled_never_deleted`.
    # 57 -> 58 (unreleased): `tk_0014_priority_team_source`.
    # 58 -> 59 (unreleased): `0038_outbox_relay_process` on the kernel lineage.
    # 59 -> 62: the reference assembly composes brand_profiles (bp_0001..bp_0003).
    # 62 -> 63 (unreleased): `ts_0006_notices` on the Template Studio lineage.
    # 63 -> 64 (unreleased): `0039_role_rights` on the kernel lineage.
    # Then the records, files and durable-timers lineages the reference app
    # composes, `tk_0015`, `tk_0016` and kernel `0043`: 82 on the joined tree.
    # Then `0042_app_key_check`: 83. (`ig_0020` is not composed here.)
    # Then `dt_0006_task_retry_at` and `dt_0007_job_schedule`: 85.
    # Then `fi_0008_record_files`: 86.
    # Then `a005_report_audit_retention` (reads and reports, changes nothing): 87.
    # Then `0045_platform_typed_claim` and `dt_0008_platform_runs`: 89.
    # Then `dt_0009_task_failed_signal` and `0048_secret_setting_rows`: 91.
    # Then `0049_public_schema_create`: 92.
    # Then `0050_places`: 93.
    # Then `0051_module_states`: 94.
    # Then `0052_road_only`: 95.
    # Then `0053_settle_save_mark`: 96.
    # Then `0054_sessions` and `0055_second_step`: 98.
    # Then `fi_0009_several_links` and `fi_0010_recycle_bin`: 100.
    # Then `0057_page_drafts`: 101.
    # Then `ts_0007_screen_messages`: 102.
    # Then `0058_message_secret`: 103.
    # Then `0059_booking_orders`: 104.
    # Then `0060_company_calendar`: 105.
    # Then `0061_link_sent`: 106.
    # Then `0062_role_retired`: 107.
    # Then `0063_access_links`: 108.
    # Then `0064_regions`: 109.
    # Then `0065_address_codes`: 110.
    # Then `0067_role_rights`: 111.
    # Then `0066_place_region`: 112.
    # Then `0068_missing_notes`: 113.
    # Then `0069_grant_history`: 114.
    # Then `re_0007_company_needs`: 115.
    # Then `re_0006_mentions`, which it now follows: 116.
    # Then `0071_push_addresses`: 117.
    # Then `oe_0004_levels`: 118.
    # Then `oe_0005_start_and_faults`: 119.
    # Then `lr_0015_attendance_completes`: 120.
    # Then `0072_audit_record_time`: 121.
    # Read from the tree on 27 December: 182, with staff_workspace, party,
    # customers and numbering now installed lineages.
    # Read from the tree on 29 December: 189, seven joined without this line. Then
    # `0082_keys_name_the_company`: 190.
    assert len(report.revisions) == 190
    owners = {a["owner"] for a in report.attribution.values()}
    assert owners == {
        "kernel",
        "assembly",
        "template_studio",
        "ticketing",
        "records",
        "files",
        "durable_timers",
        "brand_profiles",
        "staff_workspace",
        "party",
        "customers",
        "numbering",
    }


def test_every_real_revision_is_attributed_to_exactly_one_owner() -> None:
    """D1 item 5: `alembic_version` stays the truth, and every row in it is
    explainable through manifest-to-branch attribution."""
    locations = version_locations_from_ini(REPO_ROOT / "alembic.ini")
    report = run_gate(
        assembly.modules,
        locations,
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        module_planes=assembly.module_planes,
    )
    assert report.attribution["0001_initial_tenant_schema"]["owner"] == "kernel"
    assert report.attribution["a001_adopt_cfd"]["owner"] == "assembly"
    assert report.attribution["ts_0001_templates"]["owner"] == "template_studio"
    assert all(a["owner"] is not None for a in report.attribution.values())


def test_a_clean_module_lineage_composes(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
        body='    op.add_column("invoices", None, schema="mod_bill")',
    )
    report = _gate(location)
    assert report.ok, report.render()
    assert report.attribution["bl_0002_lines"]["db_schema"] == "mod_bill"


# ── Rejection 1: duplicate revision id ──────────────────────────────────────


def test_rejects_a_duplicate_revision_id(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_a",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
    )
    _write(
        location,
        "bl_0002_b",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
    )
    report = _gate(location)
    assert not report.ok
    assert "duplicate revision id 'bl_0002_lines'" in _messages(report)


# ── Rejection 2: duplicate / unregistered migration prefix ──────────────────


def test_rejects_a_revision_id_outside_its_owners_prefix(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "zz_0002_lines",
        revision="zz_0002_lines",
        down_revision="bl_0001_invoices",
    )
    report = _gate(location)
    assert not report.ok
    assert "does not match <bl>_<sequence>_<slug>" in _messages(report)


def test_rejects_a_duplicate_prefix(tmp_path: Path) -> None:
    """Two owners, one prefix: the composition is refused on the declarations
    alone, before any revision file is read."""
    other = ModuleManifest(
        code="ledger",
        version="1.0.0",
        short_code="ledg",
        migration_prefix="bl",
        migration_branch="ledger",
    )
    ledger = (
        *LEDGER,
        MigrationOwner("ledger", "bl", "ledger", module_schema("ledg")),
    )
    with pytest.raises(DuplicateMigrationPrefixError) as exc:
        NamespaceRegistry.from_manifests([BILLING_MANIFEST, other], ledger=ledger)
    assert "migration prefix 'bl'" in str(exc.value)


def test_the_gate_reports_a_namespace_fault_instead_of_raising(
    tmp_path: Path,
) -> None:
    """`run_gate` never raises for a composition problem — an operator should
    see every fault in one CI run, not one per run."""
    location = tmp_path / "never_allocated"
    _write(
        location,
        "zz_0001_invoices",
        revision="zz_0001_invoices",
        down_revision=None,
        branch_labels=("never_allocated",),
        body='    op.create_table("invoices", schema="mod_neverallocated")',
    )
    report = run_gate([NEVER_ALLOCATED_MANIFEST], [location])  # never in the ledger
    assert not report.ok
    assert "namespace composition:" in _messages(report)
    assert "MIGRATION_OWNER_LEDGER" in _messages(report)


# ── Rejection 3: duplicate / foreign branch label ───────────────────────────


def test_rejects_an_unregistered_branch_label(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location, branch_labels=("not_allocated",))
    report = _gate(location)
    assert not report.ok
    assert "branch label 'not_allocated' is not registered" in _messages(report)


def test_rejects_a_revision_relabelling_another_owners_branch(
    tmp_path: Path,
) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
        branch_labels=("kernel",),
    )
    report = _gate(location)
    assert not report.ok
    assert "may not relabel another owner's branch" in _messages(report)


def test_rejects_two_lineage_roots_in_one_location(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision=None,
        branch_labels=("billing",),
    )
    report = _gate(location)
    assert not report.ok
    assert "expected exactly ONE lineage root" in _messages(report)


# ── Rejection 4: duplicate schema claim ─────────────────────────────────────


def test_rejects_two_modules_claiming_one_schema(tmp_path: Path) -> None:
    twin = ModuleManifest(
        code="ledger",
        version="1.0.0",
        short_code="bill",
        migration_prefix="lg",
        migration_branch="ledger",
    )
    ledger = (
        *LEDGER,
        MigrationOwner("ledger", "lg", "ledger", module_schema("bill")),
    )
    with pytest.raises(DuplicateSchemaError) as exc:
        NamespaceRegistry.from_manifests([BILLING_MANIFEST, twin], ledger=ledger)
    assert "Postgres schema 'mod_bill'" in str(exc.value)


def test_rejects_a_module_creating_outside_its_own_schema(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location, body='    op.create_table("invoices", schema="mod_other")')
    report = _gate(location)
    assert not report.ok
    assert "outside its own namespace 'mod_bill'" in _messages(report)


# ── Rejection 5: duplicate table ownership ──────────────────────────────────


def test_rejects_duplicate_table_ownership(tmp_path: Path) -> None:
    """The F0 collision class: two OWNERS creating one qualified table. Same
    name, different shape, fails quietly — an `add_column` mutates the other
    module's table."""
    billing = tmp_path / "billing"
    _billing_root(billing)
    other = tmp_path / "other"
    _write(
        other,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
        body='    op.create_table("invoices", schema="mod_bill")',
    )
    report = _gate(billing, other)
    assert not report.ok
    assert "duplicate table ownership: mod_bill.invoices" in _messages(report)


def test_rejects_a_table_the_manifest_does_not_declare(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
        body='    op.create_table("undeclared", schema="mod_bill")',
    )
    report = _gate(location)
    assert not report.ok
    assert "its manifest's `tables` does not declare" in _messages(report)


def test_an_empty_table_declaration_does_not_disable_ownership_checks(
    tmp_path: Path,
) -> None:
    """An empty declaration means the module owns no tables; it is not an
    allow-all switch for whatever its migrations happen to create."""
    manifest = ModuleManifest(
        code="billing",
        version="1.0.0",
        short_code="bill",
        migration_prefix="bl",
        migration_branch="billing",
    )
    location = tmp_path / "billing"
    _billing_root(location)
    report = run_gate(
        [manifest],
        [location],
        registry=NamespaceRegistry.from_manifests([manifest], ledger=LEDGER),
    )
    assert not report.ok
    assert "its manifest's `tables` does not declare" in _messages(report)


# ── Lineage, qualification and length rules stated alongside them ───────────


def test_rejects_a_cross_lineage_down_revision(tmp_path: Path) -> None:
    """D1 item 4: cross-lineage ordering uses `depends_on`, never
    `down_revision`."""
    billing = tmp_path / "billing"
    _billing_root(billing)
    other = tmp_path / "other"
    _write(
        other,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
    )
    _write(
        billing,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="0001_root",
    )
    report = _gate(billing, other)
    assert not report.ok
    assert "cross-lineage ordering uses `depends_on`" in _messages(report)


def test_rejects_a_module_naming_a_foreign_revision_directly(tmp_path: Path) -> None:
    """AMENDED (was `test_accepts_a_cross_lineage_depends_on`).

    A literal cross-lineage `depends_on` used to be the sanctioned way for a
    module to order after another lineage. It is not, because it is a claim
    about an assembly the module has never seen: `dotmac-files` naming
    `0001_initial_tenant_schema` was true in the Starter and false in ERP, which
    hosts the tenant catalogue in its own lineage and can never run kernel 0001.

    A module declares the EFFECT (`ModuleManifest.requires`) and the assembly
    binds it. Host owners keep literal edges — see the companion test below.
    """
    billing = tmp_path / "billing"
    other = tmp_path / "other"
    _write(
        other,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
    )
    _billing_root(billing, depends_on="0001_root")
    report = _gate(billing, other)
    assert not report.ok
    assert "declare the effect in `requires`" in _messages(report)


def test_a_host_owner_may_still_name_a_revision_directly(tmp_path: Path) -> None:
    """Sensitivity proof for the rule above: it must fire on MODULE lineages
    only. The kernel and the assembly ARE the deployment, so naming one of their
    own revisions asserts nothing about anybody else's."""
    kernel = tmp_path / "kernel"
    _write(
        kernel,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
    )
    _write(
        kernel,
        "0002_next",
        revision="0002_next",
        down_revision="0001_root",
        branch_labels=None,
        depends_on="0001_root",
    )
    report = _gate(kernel)
    assert "declare the effect in `requires`" not in _messages(report)


def test_rejects_a_revision_id_over_the_alembic_column_length(
    tmp_path: Path,
) -> None:
    location = tmp_path / "billing"
    long_id = "bl_0001_" + "x" * 40
    _billing_root(location, revision=long_id)
    report = _gate(location)
    assert not report.ok
    assert "VARCHAR(32)" in _messages(report)


def test_rejects_module_ddl_that_depends_on_search_path(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location, body='    op.create_table("invoices")')
    report = _gate(location)
    assert not report.ok
    assert "omits `schema=`" in _messages(report)
    assert "never depend on `search_path`" in _messages(report)


def test_rejects_module_ddl_hidden_in_a_local_helper(tmp_path: Path) -> None:
    """Putting DDL behind an upgrade helper must not bypass the AST gate."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body="    _create_invoices()",
        extra=(
            '\n\ndef _create_invoices() -> None:\n    op.create_table("invoices")\n'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "omits `schema=`" in _messages(report)


def test_rejects_module_ddl_targeting_another_schema(tmp_path: Path) -> None:
    """Qualification alone is insufficient: mutating another owner's schema
    is exactly the cross-module writer path D1 closes."""
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
        body='    op.add_column("invoices", None, schema="mod_other")',
    )
    report = _gate(location)
    assert not report.ok
    assert "targets schema 'mod_other' outside its own namespace" in _messages(report)


def test_accepts_constants_and_local_helpers_for_schema_qualified_ddl(
    tmp_path: Path,
) -> None:
    """The safe helpers D1 publishes must also be statically understandable;
    otherwise the enforcement would reject its own recommended path."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body="    _create_invoices()",
        extra=(
            '\n\nSCHEMA = module_schema("bill")\n\n'
            "def _create_invoices() -> None:\n"
            '    op.create_table("invoices", schema=SCHEMA)\n'
        ),
    )
    report = _gate(location)
    assert report.ok, report.render()


def test_a_fully_qualified_foreign_key_is_accepted(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(location)
    _write(
        location,
        "bl_0002_lines",
        revision="bl_0002_lines",
        down_revision="bl_0001_invoices",
        body=(
            '    op.create_foreign_key("fk_lines_invoice", "invoice_lines", '
            '"invoices", ["invoice_id"], ["id"], '
            'source_schema="mod_bill", referent_schema="mod_bill")'
        ),
    )
    report = _gate(location)
    assert report.ok, report.render()


def test_rejects_an_unqualified_inline_foreign_key(tmp_path: Path) -> None:
    """A schema on `op.create_table` does not qualify the SQLAlchemy FK target;
    the referent must carry its schema too."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", '
            'sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]), '
            'schema="mod_bill")'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "ForeignKeyConstraint(referent)" in _messages(report)


def test_an_annotated_alembic_revision_is_scanned(tmp_path: Path) -> None:
    """Current Alembic templates type-annotate revision metadata. The gate
    must attribute those files rather than reporting a misleading empty dir."""
    location = tmp_path / "billing"
    location.mkdir()
    path = location / "bl_0001_invoices.py"
    path.write_text(
        "revision: str = 'bl_0001_invoices'\n"
        "down_revision: str | None = None\n"
        "branch_labels: tuple[str, ...] = ('billing',)\n"
        "depends_on: str | None = None\n\n"
        "def upgrade() -> None:\n"
        "    op.create_table('invoices', schema='mod_bill')\n",
        encoding="utf-8",
    )
    record = scan_revision_file(path, location)
    assert record is not None
    assert record.revision == "bl_0001_invoices"
    assert _gate(location).ok


def test_rejects_module_raw_sql_that_never_names_its_schema(
    tmp_path: Path,
) -> None:
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    op.execute("ALTER TABLE invoices ENABLE ROW LEVEL SECURITY")'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "raw SQL never names 'mod_bill'" in _messages(report)


def test_accepts_module_raw_sql_that_is_fully_qualified(tmp_path: Path) -> None:
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            "    op.execute("
            '"ALTER TABLE mod_bill.invoices ENABLE ROW LEVEL SECURITY")'
        ),
    )
    report = _gate(location)
    assert report.ok, report.render()


def test_accepts_schema_qualified_sql_over_a_bounded_table_loop(
    tmp_path: Path,
) -> None:
    """Released modules emit repetitive policy DDL from constant table sets."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    for table in ("invoices", "invoice_lines"):\n'
            '        op.execute(f"ALTER TABLE mod_bill.{table} "\n'
            '                   "ENABLE ROW LEVEL SECURITY")'
        ),
    )
    report = _gate(location)
    assert report.ok, report.render()


def test_accepts_schema_qualified_sql_from_a_pure_local_builder(
    tmp_path: Path,
) -> None:
    """A local builder is inspectable when every return names the owner schema."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    op.execute(_policy_sql("invoices"))'
        ),
        extra=(
            "\n\ndef _policy_sql(table: str) -> str:\n"
            '    return f"ALTER TABLE mod_bill.{table} " \\\n'
            '        "ENABLE ROW LEVEL SECURITY"\n'
        ),
    )
    report = _gate(location)
    assert report.ok, report.render()


def test_rejects_a_local_sql_builder_without_owner_schema_evidence(
    tmp_path: Path,
) -> None:
    """Sensitivity: recognizing helpers must not turn dynamic SQL into a pass."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    op.execute(_policy_sql("invoices"))'
        ),
        extra=(
            "\n\ndef _policy_sql(table: str) -> str:\n"
            '    return f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"\n'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "raw SQL never names 'mod_bill'" in _messages(report)


def test_rejects_an_external_builder_that_matches_a_local_function_name(
    tmp_path: Path,
) -> None:
    """Sensitivity: an attribute call must not borrow a local helper's proof."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    op.execute(external.policy_sql("invoices"))'
        ),
        extra=(
            "\n\ndef policy_sql(table: str) -> str:\n"
            '    return f"ALTER TABLE mod_bill.{table} " \\\n'
            '        "ENABLE ROW LEVEL SECURITY"\n'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "<uninspectable dynamic SQL>" in _messages(report)


def test_rejects_an_external_text_wrapper_even_with_qualified_input(
    tmp_path: Path,
) -> None:
    """Sensitivity: a runtime wrapper cannot certify the string it receives."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body=(
            '    op.create_table("invoices", schema="mod_bill")\n'
            '    op.execute(external.text("ALTER TABLE mod_bill.invoices "\n'
            '                             "ENABLE ROW LEVEL SECURITY"))'
        ),
    )
    report = _gate(location)
    assert not report.ok
    assert "<uninspectable dynamic SQL>" in _messages(report)


def _reads(tmp_path: Path, body: str, *, constants: str = "", helpers: str = "") -> str:
    """What the gate says of a step that makes its table and then does ``body``."""
    location = tmp_path / "billing"
    _billing_root(
        location,
        body='    op.create_table("invoices", schema="mod_bill")\n' + body,
        extra=f"\n\n{constants}\n{helpers}",
    )
    return _messages(_gate(location))


@pytest.mark.parametrize(
    "body",
    [
        '    op.execute(f"ALTER TABLE {_S}.{_T} ENABLE ROW LEVEL SECURITY")',
        '    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")',
        '    op.execute("ALTER TABLE {}.invoices FORCE ...".format(_S))',
        '    op.execute("ALTER TABLE {s}.invoices FORCE ...".format(s=_S))',
        "    op.execute(_TEXT)",
        '    where = f"{_S}.{_T}"\n    op.execute(f"ALTER TABLE {where} FORCE")',
        # one name for the turns of two lists
        '    for t in _TABLES:\n        op.execute(f"ALTER TABLE {_S}.{t} FORCE")\n'
        '    for t in ("x", "y"):\n        op.execute(f"GRANT SELECT ON {_S}.{t}")',
        '    op.execute("DROP TABLE " + ", ".join(f"{_S}.{t}" for t in _TABLES))',
        "    for one in stamping_trigger_ddl(_T, schema=_S):\n        op.execute(one)",
        "    for line in road_table_statements(_S, _T):\n        op.execute(line)",
        "    op.execute(\"SET LOCAL lock_timeout = '5s'\")",
    ],
)
def test_reads_a_schema_that_is_a_constant_of_the_step(
    tmp_path: Path, body: str
) -> None:
    said = _reads(tmp_path, body, constants=_CONSTANTS)
    assert not said, said


_CONSTANTS = """
from dotmac_kernel.command_guard import road_table_statements
from dotmac_kernel.resource_api import stamping_trigger_ddl

_S, _T = "mod_bill", "invoices"
_OTHER = "mod_people"
_TABLES = ("invoices", "invoice_lines")
_WHERE = f"{_S}.{_T}"
_TEXT = f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY"
"""


@pytest.mark.parametrize(
    "body",
    [
        '    op.execute(f"ALTER TABLE {_OTHER}.{_T} FORCE ROW LEVEL SECURITY")',
        '    op.execute("DELETE FROM {}.employees".format(_OTHER))',
        '    for t in _TABLES:\n        op.execute(f"GRANT SELECT ON {_OTHER}.{t}")',
        "    for line in road_table_statements(_OTHER, _T):\n        op.execute(line)",
        '    op.execute("DROP TABLE " + ", ".join(f"{_OTHER}.{t}" for t in _TABLES))',
        # a statement that only begins as a setting
        "    op.execute(f\"SET LOCAL lock_timeout = '5s'; DELETE FROM {_OTHER}.x\")",
    ],
)
def test_a_constant_that_names_another_modules_schema_is_found(
    tmp_path: Path, body: str
) -> None:
    said = _reads(tmp_path, body, constants=_CONSTANTS)
    assert "raw SQL never names 'mod_bill'" in said


@pytest.mark.parametrize(
    ("body", "helpers"),
    [
        ('    op.execute(f"ALTER TABLE {op.get_context()}.x FORCE")', ""),
        ('    op.execute("ALTER TABLE {}.x FORCE".format(asked()))', ""),
        # a parameter hides the constant of that name
        ("    _go('x')", 'def _go(_S):\n    op.execute(f"ALTER TABLE {_S}.x FORCE")\n'),
        # so does a name set again from something asked
        ('    _S = asked()\n    op.execute(f"ALTER TABLE {_S}.x FORCE")', ""),
        # one way out that can't be read makes the whole unread
        ("    op.execute(_TEXT if asked() else asked())", ""),
        # the turn of a list made elsewhere, though the name was plain before
        (
            '    t = "mod_bill.invoices"\n    for t in asked():\n'
            '        op.execute(f"ALTER TABLE {t} FORCE")',
            "",
        ),
        # changed between the turn and the statement
        (
            '    for t in ("mod_bill.invoices",):\n        t = asked(t)\n'
            '        op.execute(f"ALTER TABLE {t} FORCE")',
            "",
        ),
        # the kernel's function name, made here
        (
            "    for line in function_statements('mod_bill.f()', app=False):\n"
            "        op.execute(line)",
            "def function_statements(name, app):\n    return asked(name)\n",
        ),
    ],
)
def test_a_name_made_at_run_time_is_still_refused(
    tmp_path: Path, body: str, helpers: str
) -> None:
    said = _reads(tmp_path, body, constants=_CONSTANTS, helpers=helpers)
    assert "raw SQL never names 'mod_bill'" in said


@pytest.mark.parametrize(
    ("target", "refused"),
    [
        ('f"{_S}.customers.id"', False),
        ('f"{_S}.{name}.id"', False),
        ('f"{name}.id"', True),
        ('"customers.id"', True),
    ],
)
def test_a_foreign_keys_schema_may_be_a_constant(
    tmp_path: Path, target: str, refused: bool
) -> None:
    said = _reads(
        tmp_path,
        "    _more(op.get_context())",
        constants=_CONSTANTS,
        helpers=(
            "def _more(name):\n"
            '    op.create_table("invoices", sa.ForeignKeyConstraint(["c"], '
            f"[{target}]), schema=_S)\n"
        ),
    )
    assert ("ForeignKeyConstraint(referent)" in said) is refused, said


@pytest.mark.parametrize(
    ("later", "refused"),
    [
        ('    op.drop_table("old_lines", schema="mod_bill")', False),
        ('    op.execute("DROP TABLE mod_bill.old_lines, mod_bill.x")', False),
        ('    op.drop_table("old_lines", schema=asked())', True),
        (
            '    op.drop_table("old_lines", schema="mod_bill")\n'
            '    op.create_table("old_lines", schema="mod_bill")',
            True,
        ),
    ],
)
def test_a_table_a_later_step_drops_needs_no_declaration(
    tmp_path: Path, later: str, refused: bool
) -> None:
    location = tmp_path / "billing"
    _billing_root(location, body='    op.create_table("old_lines", schema="mod_bill")')
    _write(
        location,
        "bl_0002_no_lines",
        revision="bl_0002_no_lines",
        down_revision="bl_0001_invoices",
        body=later,
    )
    said = _messages(_gate(location))
    assert ("creates mod_bill.old_lines" in said) is refused, said


def test_rejects_a_stateful_module_that_ships_no_lineage(tmp_path: Path) -> None:
    """A module owning a schema whose migrations are not in any selected
    location: its models would map to tables nothing creates."""
    other = tmp_path / "other"
    _write(
        other,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
    )
    report = _gate(other)
    assert not report.ok
    assert "no selected version location carries its lineage" in _messages(report)


# ── Scanner behaviour ───────────────────────────────────────────────────────


def test_downgrade_ddl_is_not_an_ownership_claim(tmp_path: Path) -> None:
    """`downgrade()` legitimately re-creates what `upgrade()` replaced (the
    kernel's own `0003_party_identity` rebuilds the pre-Party tables). Only
    `upgrade()` establishes ownership."""
    path = tmp_path / "0001_x.py"
    path.write_text(
        "from alembic import op\n\n"
        "revision = '0001_x'\ndown_revision = None\n"
        "branch_labels = ('kernel',)\ndepends_on = None\n\n\n"
        "def upgrade() -> None:\n    op.create_table('new_one')\n\n\n"
        "def downgrade() -> None:\n    op.create_table('old_one')\n",
        encoding="utf-8",
    )
    record = scan_revision_file(path, tmp_path)
    assert record is not None
    assert record.creates_tables == ("public.new_one",)


def test_a_helper_module_in_a_version_location_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "helpers.py"
    path.write_text("VALUE = 1\n", encoding="utf-8")
    assert scan_revision_file(path, tmp_path) is None


def test_version_locations_are_read_from_the_alembic_config() -> None:
    """The gate reads the config the deployment actually uses — a location
    added to `alembic.ini` is automatically one the gate must attribute."""
    locations = version_locations_from_ini(REPO_ROOT / "alembic.ini")
    assert len(locations) == 12
    assert all(location.is_dir() for location in locations)


def test_a_missing_version_location_is_a_violation(tmp_path: Path) -> None:
    report = _gate(tmp_path / "does-not-exist")
    assert not report.ok
    assert "does not exist" in _messages(report)


# ── Logical prerequisites ───────────────────────────────────────────────────
#
# The static half of the contract. These catch a binding that is wrong on its
# face; `dotmac_kernel.migrations.verify` catches one that is wrong about the
# database. Both are needed — a declaration is exactly the thing that can lie.

TENANT_SCOPE = "tenant_scope_catalog.v1"

REQUIRING_MANIFEST = ModuleManifest(
    code="billing",
    version="1.0.0",
    short_code="bill",
    migration_prefix="bl",
    migration_branch="billing",
    tables=("invoices",),
    requires=(TENANT_SCOPE,),
)


def _requiring_gate(*locations: Path, bindings=()):
    """Uses the REAL host owners.

    An earlier draft fabricated a `kernel` owner to control its `provides`;
    `NamespaceRegistry` rejected it, correctly — a host owner that contradicts
    the shipped ledger is exactly the drift the registry exists to catch. The
    "lineage that never claimed the effect" case is therefore expressed with a
    MODULE owner (`billing`, which declares no `provides`), which is also the
    more realistic mistake.
    """
    ledger = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)
    return run_gate(
        [REQUIRING_MANIFEST],
        list(locations),
        registry=NamespaceRegistry.from_manifests([REQUIRING_MANIFEST], ledger=ledger),
        bindings=list(bindings),
    )


def _kernel_root(location: Path) -> None:
    _write(
        location,
        "0001_root",
        revision="0001_root",
        down_revision=None,
        branch_labels=("kernel",),
    )


def test_composing_a_module_whose_requirement_is_unbound_fails_closed(
    tmp_path: Path,
) -> None:
    """An assembly that cannot supply an effect must not compose a module that
    needs one. Plane intent is a separate declaration and cannot soften this."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(billing, kernel)
    assert not report.ok
    assert "binds no provider" in _messages(report)


def test_a_bound_requirement_composes(tmp_path: Path) -> None:
    """Sensitivity proof: the unbound check must pass once bound, or it is
    asserting something other than boundness."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0001_root", "kernel")],
    )
    assert report.ok, report.render()


def test_a_selectable_module_without_an_explicit_selection_is_rejected(
    tmp_path: Path,
) -> None:
    manifest = ModuleManifest(
        code="billing",
        version="1.0.0",
        short_code="bill",
        migration_prefix="bl",
        migration_branch="billing",
        tables=("invoices",),
        platform_tables=("platform_invoices",),
        requires=("module_database_roles.v1",),
        tenant_requires=(TENANT_SCOPE,),
        supported_plane_sets=(
            (ModulePlane.TENANT,),
            (ModulePlane.PLATFORM,),
            (ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    )
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(
        billing,
        body=(
            "    selected_module_planes('billing')\n"
            '    op.create_table("invoices", schema="mod_bill")'
        ),
    )
    ledger = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)
    report = run_gate(
        [manifest],
        [billing, kernel],
        registry=NamespaceRegistry.from_manifests([manifest], ledger=ledger),
        bindings=[
            PrerequisiteBinding("module_database_roles.v1", "0001_root", "kernel"),
            PrerequisiteBinding(TENANT_SCOPE, "0001_root", "kernel"),
        ],
        module_planes=[],
    )
    assert not report.ok
    assert "no plane selection" in _messages(report)


def test_only_selected_plane_requirements_are_mandatory(tmp_path: Path) -> None:
    manifest = ModuleManifest(
        code="billing",
        version="1.0.0",
        short_code="bill",
        migration_prefix="bl",
        migration_branch="billing",
        tables=("invoices",),
        platform_tables=("platform_invoices",),
        requires=("module_database_roles.v1",),
        tenant_requires=(TENANT_SCOPE,),
        supported_plane_sets=(
            (ModulePlane.TENANT,),
            (ModulePlane.PLATFORM,),
            (ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    )
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(
        billing,
        body=(
            "    selected_module_planes('billing')\n"
            '    op.create_table("invoices", schema="mod_bill")'
        ),
    )
    ledger = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)
    roles = [PrerequisiteBinding("module_database_roles.v1", "0001_root", "kernel")]
    platform = [ModulePlaneSelection("billing", (ModulePlane.PLATFORM,))]
    report = run_gate(
        [manifest],
        [billing, kernel],
        registry=NamespaceRegistry.from_manifests(
            [manifest], ledger=ledger, module_planes=platform
        ),
        bindings=roles,
        module_planes=platform,
    )
    assert report.ok, report.render()

    tenant = [ModulePlaneSelection("billing", (ModulePlane.TENANT,))]
    report = run_gate(
        [manifest],
        [billing, kernel],
        registry=NamespaceRegistry.from_manifests(
            [manifest], ledger=ledger, module_planes=tenant
        ),
        bindings=roles,
        module_planes=tenant,
    )
    assert not report.ok
    assert TENANT_SCOPE in _messages(report)
    assert "binds no provider" in _messages(report)


def test_selectable_module_lineage_must_consume_the_assembly_selection(
    tmp_path: Path,
) -> None:
    """A manifest field that no migration reads is documentary, not a guard.

    Sensitivity proof: the selection and its provider bindings are both valid,
    but the migration remains unconditional.  The static gate must reject that
    lineage before its DDL can create the unselected plane.
    """
    manifest = ModuleManifest(
        code="billing",
        version="1.0.0",
        short_code="bill",
        migration_prefix="bl",
        migration_branch="billing",
        tables=("invoices",),
        platform_tables=("platform_invoices",),
        requires=("module_database_roles.v1",),
        tenant_requires=(TENANT_SCOPE,),
        supported_plane_sets=(
            (ModulePlane.TENANT,),
            (ModulePlane.PLATFORM,),
            (ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    )
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    selection = [ModulePlaneSelection("billing", (ModulePlane.PLATFORM,))]
    ledger = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)
    report = run_gate(
        [manifest],
        [billing, kernel],
        registry=NamespaceRegistry.from_manifests(
            [manifest], ledger=ledger, module_planes=selection
        ),
        bindings=[
            PrerequisiteBinding("module_database_roles.v1", "0001_root", "kernel")
        ],
        module_planes=selection,
    )
    assert not report.ok
    assert "never consumes its explicit assembly plane selection" in _messages(report)


def test_reachable_plane_selection_call_satisfies_the_gate(tmp_path: Path) -> None:
    """Sensitivity proof for the consumer check's accepted path."""
    manifest = ModuleManifest(
        code="billing",
        version="1.0.0",
        short_code="bill",
        migration_prefix="bl",
        migration_branch="billing",
        tables=("invoices",),
        platform_tables=("platform_invoices",),
        supported_plane_sets=(
            (ModulePlane.TENANT,),
            (ModulePlane.PLATFORM,),
            (ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    )
    billing = tmp_path / "billing"
    _billing_root(
        billing,
        body=(
            "    selected_module_planes('billing')\n"
            '    op.create_table("invoices", schema="mod_bill")'
        ),
    )
    selection = [ModulePlaneSelection("billing", (ModulePlane.PLATFORM,))]
    ledger = (*HOST_MIGRATION_OWNERS, BILLING_OWNER)
    report = run_gate(
        [manifest],
        [billing],
        registry=NamespaceRegistry.from_manifests(
            [manifest], ledger=ledger, module_planes=selection
        ),
        module_planes=selection,
    )
    assert report.ok, report.render()


def test_a_binding_to_a_lineage_that_never_claimed_the_effect_is_rejected(
    tmp_path: Path,
) -> None:
    """The wishful binding: pointing at a real, composed revision of a lineage
    that does not supply the effect at all. Here `billing` owns a real lineage
    and declares no `provides`, so binding a tenant catalogue to it is a claim
    nobody made."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "bl_0001_invoices", "billing")],
    )
    assert not report.ok
    assert "does not declare" in _messages(report)


def test_a_binding_to_an_unknown_owner_is_rejected_not_skipped(
    tmp_path: Path,
) -> None:
    """A typo in `provider_owner` used to SKIP the `provides` check entirely, so
    a misspelt lineage name silently disabled the guard below it. An owner that
    cannot be checked is refused."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0001_root", "kernal")],
    )
    assert not report.ok
    assert "not an owner in this composition" in _messages(report)


def test_a_binding_whose_revision_belongs_to_another_lineage_is_rejected(
    tmp_path: Path,
) -> None:
    """Both halves individually plausible, the pair a lie — the shape a review
    skims past. `bl_0001_invoices` is real and `kernel` is real; the revision
    just is not the kernel's."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "bl_0001_invoices", "kernel")],
    )
    assert not report.ok
    assert "actually belongs to 'billing'" in _messages(report)


def test_a_binding_to_an_uncomposed_revision_is_rejected(tmp_path: Path) -> None:
    """A binding naming a revision this deployment never runs — the failure the
    old physical `depends_on` produced, now caught at the binding instead."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0099_absent", "kernel")],
    )
    assert not report.ok
    assert "never runs" in _messages(report)


def test_a_migration_may_not_require_more_than_its_manifest_admits(
    tmp_path: Path,
) -> None:
    """The manifest is what an assembly reads when deciding whether it can
    install a module. A migration quietly needing a second effect would pass
    that check and then fail at `alembic upgrade`, half-migrated."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    path = billing / "bl_0001_invoices.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "depends_on = None",
            "REQUIRES = ('tenant_scope_catalog.v1', 'module_database_roles.v1')\n"
            "depends_on = resolve_depends_on(REQUIRES)",
        ),
        encoding="utf-8",
    )
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0001_root", "kernel")],
    )
    assert not report.ok
    assert "module_database_roles.v1" in _messages(report)
    assert "does not declare in `requires`" in _messages(report)


def test_the_drift_check_is_quiet_when_migration_and_manifest_agree(
    tmp_path: Path,
) -> None:
    """Sensitivity proof for the drift check."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    path = billing / "bl_0001_invoices.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "depends_on = None",
            "REQUIRES = ('tenant_scope_catalog.v1',)\n"
            "depends_on = resolve_depends_on(REQUIRES)",
        ),
        encoding="utf-8",
    )
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0001_root", "kernel")],
    )
    assert report.ok, report.render()


def test_the_scanner_reads_a_resolved_depends_on_without_importing_it(
    tmp_path: Path,
) -> None:
    """Static read matters: importing a migration to learn its identity would
    execute it, and the gate runs over files that may not be installed."""
    billing = tmp_path / "billing"
    _billing_root(billing)
    path = billing / "bl_0001_invoices.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "depends_on = None",
            "REQUIRES = ('tenant_scope_catalog.v1',)\n"
            "depends_on = resolve_depends_on(REQUIRES)",
        ),
        encoding="utf-8",
    )
    record = scan_revision_file(path, billing)
    assert record is not None
    assert record.resolves_prerequisites
    assert record.declared_prerequisites == (TENANT_SCOPE,)
    assert record.depends_on == ()


def test_the_scanner_reads_every_plane_specific_prerequisite(tmp_path: Path) -> None:
    billing = tmp_path / "billing"
    _billing_root(billing)
    path = billing / "bl_0001_invoices.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "depends_on = None",
            "COMMON = ('module_database_roles.v1',)\n"
            "TENANT = ('tenant_scope_catalog.v1',)\n"
            "PLATFORM = ()\n"
            "depends_on = resolve_depends_on(\n"
            "    COMMON, module='billing', tenant=TENANT, platform=PLATFORM\n"
            ")",
        ),
        encoding="utf-8",
    )
    record = scan_revision_file(path, billing)
    assert record is not None
    assert record.declared_prerequisites == (
        "module_database_roles.v1",
        "tenant_scope_catalog.v1",
    )


def test_a_host_owner_may_provide_without_a_central_declaration(
    tmp_path: Path,
) -> None:
    """ERP binds `provider_owner="assembly"`, and the shipped
    `ASSEMBLY_MIGRATION_OWNER` declares `provides=()`.

    That is not an omission to fix by adding a declaration: the ledger row is
    SHARED by every deployment, while what an assembly supplies is per-deployment.
    ERP's assembly lineage hosts the tenant catalogue; the vendor control plane's
    does not. A central `provides` would assert both, and the false half would
    tell a tenant-scoped module that a platform-only deployment can host it.

    Regression: the strict check rejected ERP's real bindings, and nothing
    noticed because the ERP test exercised binding RESOLUTION rather than the
    composed gate.
    """
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "0001_root", "assembly")],
    )
    assert "does not declare" not in _messages(report)


def test_a_module_owner_still_needs_its_declaration(tmp_path: Path) -> None:
    """Sensitivity proof for the exemption above: it must apply to HOST owners
    only. A module's ledger row is fleet-wide and immutable, so `provides` there
    is a real claim and stays checked."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    report = _requiring_gate(
        billing,
        kernel,
        bindings=[PrerequisiteBinding(TENANT_SCOPE, "bl_0001_invoices", "billing")],
    )
    assert not report.ok
    assert "does not declare" in _messages(report)


def test_a_module_may_claim_an_effect_in_its_own_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A module can't write into the kernel's ledger: the effect names its maker.
    Another module's name there still supplies nothing."""
    billing, kernel = tmp_path / "billing", tmp_path / "kernel"
    _kernel_root(kernel)
    _billing_root(billing)
    bound = [PrerequisiteBinding(TENANT_SCOPE, "bl_0001_invoices", "billing")]
    said = {}
    for owner in ("billing", "people"):
        spec = PrerequisiteSpec(name=TENANT_SCOPE, summary="made up", owner=owner)
        monkeypatch.setattr(gate, "prerequisite", lambda _, spec=spec: spec)
        said[owner] = _messages(_requiring_gate(billing, kernel, bindings=bound))
    assert "does not declare" not in said["billing"]
    assert "does not declare" in said["people"]
