"""Structural guarantees of the import run ledger (ADR-0025).

The behavioural contract lives in `tests/unit/test_imports.py`. What is checked
here is the shape the behaviour depends on: that a dry run holds nothing it
could mutate with, that the ledger never learns a domain's identity, and that
the module stays importable without a configured database.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
import re
import tomllib

import dotmac_imports
import pytest
from dotmac_files.manifest import module as files_module
from dotmac_imports.contracts import DEFAULT_MAX_ROWS
from dotmac_imports.kinds import CheckingKind, ImportKind
from dotmac_imports.manifest import module
from dotmac_imports.models import (
    TENANT_TABLES,
    ImportCancelRequest,
    ImportMatching,
    ImportPartition,
    ImportRun,
    ImportRunRow,
)
from dotmac_imports.settings import (
    ATOMIC_MAX_ROWS,
    DATE_ORDER,
    DECIMAL_SIGN,
    GOOD_ROWS_MAX_ROWS,
    KEEP_FILE_DAYS,
    NO_PROGRESS_MINUTES,
    UNMATCHED_DAYS,
)
from dotmac_kernel.flags import FlagCatalogue
from dotmac_kernel.migrations.gate import scan_revision_file
from dotmac_kernel.namespaces import (
    IMPORTS_MIGRATION_OWNER,
    MIGRATION_OWNER_LEDGER,
    NamespaceRegistry,
    revision_id_pattern,
)
from dotmac_kernel.permissions import PermissionCatalogue
from dotmac_kernel.settings_pages import undeclared_settings, validate_settings_pages
from sqlalchemy import ForeignKeyConstraint, UniqueConstraint

PACKAGE = (
    pathlib.Path(__file__).resolve().parents[2]
    / "packages/dotmac-imports/src/dotmac_imports"
)
SERVICE = PACKAGE / "service.py"
PARTITIONING = PACKAGE / "partitioning.py"
RECORDS = PACKAGE / "records.py"
MIGRATION = PACKAGE / "migrations/versions/im_0001_import_runs.py"
MIGRATIONS = sorted((PACKAGE / "migrations/versions").glob("im_*.py"))


def _function(source: str, name: str) -> ast.FunctionDef:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _parameter_names(function: ast.FunctionDef) -> set[str]:
    args = function.args
    return {
        argument.arg
        for argument in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if argument.arg
    }


def _mentions_a_writer(function: ast.FunctionDef) -> bool:
    """Whether anything in this function could reach a domain mutation.

    Deliberately broad — parameter names, bare names, attribute access and
    annotations. A narrow check (say, only `.apply(` calls) would pass a
    function that received an applier and handed it to a helper, which is
    exactly how the property would be lost in a later refactor.
    """
    if any("writ" in name.lower() for name in _parameter_names(function)):
        return True
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and "write" in node.id.lower():
            return True
        if isinstance(node, ast.Attribute) and node.attr in {
            "write",
            "writer",
            "write_record",
        }:
            return True
        # A keyword argument name is neither a Name nor an Attribute node. The
        # sensitivity proof below caught this omission: without it, a function
        # that forwarded `applier=x` to a helper read as clean.
        if isinstance(node, ast.keyword) and "writ" in (node.arg or "").lower():
            return True
    return False


# ── the property ADR-0025 § 2 exists for ────────────────────────────────────


def test_the_dry_run_entry_point_holds_nothing_that_could_mutate() -> None:
    """ERP proved a dry run never wrote with an AST guard over `if dry_run:`
    shapes, and its own docstring concedes the guard does not check polarity —
    a backwards guard passes. Sub relies on the same discipline while committing
    every 200 rows. Here the applier is not in scope at all, so there is no
    branch to invert and no call site to guard."""
    assert not _mentions_a_writer(
        _function(SERVICE.read_text(encoding="utf-8"), "validate_next_chunk")
    )
    assert not _mentions_a_writer(
        _function(
            PARTITIONING.read_text(encoding="utf-8"),
            "validate_claimed_partition",
        )
    )
    records = RECORDS.read_text(encoding="utf-8")
    assert not _mentions_a_writer(_function(records, "judge"))


def test_the_trials_view_of_a_kind_has_no_writer() -> None:
    declared = {field.name for field in dataclasses.fields(CheckingKind)}
    assert not declared & {"write", "writer", "locks", "acquire"}
    assert "write" in {field.name for field in dataclasses.fields(ImportKind)}


def test_the_detector_fires_on_a_function_that_does_hold_one() -> None:
    """Sensitivity proof, in the three shapes the property could be lost:
    taking the applier, naming it, or calling through it."""
    for source in (
        "def validate_next_chunk(db, *, rows, writer):\n    pass\n",
        "def validate_next_chunk(db, *, rows, x):\n"
        "    return _process(db, writer=x)\n",
        "def validate_next_chunk(db, *, rows, x):\n    return x.write(rows)\n",
    ):
        assert _mentions_a_writer(_function(source, "validate_next_chunk"))


def test_the_detector_does_fire_on_the_apply_entry_point() -> None:
    """Specificity: `apply_next_chunk` is supposed to write. A detector that
    did not flag it would be measuring nothing."""
    assert _mentions_a_writer(
        _function(SERVICE.read_text(encoding="utf-8"), "apply_next_chunk")
    )


def test_an_apply_run_can_only_be_created_by_promotion() -> None:
    """`create_dry_run` takes no `dry_run` flag: an apply run exists only as the
    promotion of a validated one, so it cannot be requested directly."""
    parameters = _parameter_names(
        _function(SERVICE.read_text(encoding="utf-8"), "create_dry_run")
    )
    assert "dry_run" not in parameters


def test_processing_entry_points_take_verified_bytes_not_free_form_rows() -> None:
    """The digest check must guard the content actually decoded and processed.
    A `rows` parameter would reopen the gap where promotion verifies one file
    and apply mutates from an unrelated caller sequence."""
    source = SERVICE.read_text(encoding="utf-8")
    for name in ("validate_next_chunk", "apply_next_chunk", "apply_atomic"):
        parameters = _parameter_names(_function(source, name))
        assert "data" in parameters
        assert "rows" not in parameters


def test_partition_io_and_database_settlement_are_separate_entry_points() -> None:
    """A provider read may block or fail and must not run while a claim row is
    locked. The read phase therefore cannot accept a session, and the two
    settlement phases cannot accept an opener."""
    source = PARTITIONING.read_text(encoding="utf-8")
    read_parameters = _parameter_names(_function(source, "read_claimed_partition"))
    assert "db" not in read_parameters
    assert "open_partition" in read_parameters

    for name in ("validate_claimed_partition", "apply_claimed_partition"):
        parameters = _parameter_names(_function(source, name))
        assert "db" in parameters
        assert "prepared" in parameters
        assert "open_partition" not in parameters


def test_the_partition_phase_guard_rejects_the_old_lock_then_read_shape() -> None:
    old_shape = """
def validate_claimed_partition(db, claim, *, open_partition, validator):
    return settle(db, open_partition(claim.file_id), validator)
"""
    function = _function(old_shape, "validate_claimed_partition")
    parameters = _parameter_names(function)
    assert "db" in parameters and "open_partition" in parameters


# ── the ledger carries no domain identity ───────────────────────────────────


def test_no_ledger_column_is_a_foreign_key_into_a_domain_table() -> None:
    """ADR-0025 § 3. Sub's shared `import_run_rows` carries `payment_id` and
    `record_created`, welding one domain's money concerns into the table every
    other domain would share. The reference runs the other way here."""
    # `fullname` omits the schema for the kernel's own `public` tables.
    permitted = {"tenants", "mod_imports.import_runs"}
    for table in (
        ImportRun.__table__,
        ImportRunRow.__table__,
        ImportPartition.__table__,
        ImportCancelRequest.__table__,
    ):
        for constraint in table.constraints:
            if not isinstance(constraint, ForeignKeyConstraint):
                continue
            targets = {element.column.table.fullname for element in constraint.elements}
            assert targets <= permitted, (
                f"{table.fullname}.{constraint.name} references {targets} — the "
                "ledger records an opaque result, never a domain row"
            )


def test_no_column_name_suggests_a_domain() -> None:
    """A weaker but independent guard on the same rule: a column named for one
    product's noun is the shape the defect took in the source."""
    forbidden = ("payment", "invoice", "customer", "subscriber", "employee", "asset")
    for table in (
        ImportRun.__table__,
        ImportRunRow.__table__,
        ImportPartition.__table__,
        ImportCancelRequest.__table__,
    ):
        for column in table.columns:
            assert not any(word in column.name for word in forbidden), column.name


def test_the_row_ledger_minimises_imported_content() -> None:
    """The source bytes stay in dotmac-files. The run ledger records a stable
    fingerprint for repair/idempotency without becoming a second PII store."""
    columns = ImportRunRow.__table__.c
    assert "row_values" not in columns
    assert not columns.row_fingerprint_sha256.nullable
    assert columns.row_fingerprint_sha256.type.length == 64
    assert "error_code" in columns

    migration = MIGRATION.read_text(encoding="utf-8")
    fingerprint_column = (
        'sa.Column("row_fingerprint_sha256", sa.String(64), nullable=False)'
    )
    assert fingerprint_column in migration
    assert 'sa.Column("row_values"' not in migration


# ── tenancy ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "table",
    (
        ImportRun.__table__,
        ImportRunRow.__table__,
        ImportPartition.__table__,
        ImportCancelRequest.__table__,
    ),
)
def test_every_ledger_table_is_tenant_scoped(table) -> None:  # type: ignore[no-untyped-def]
    """Hard rule 11. Neither source product has a tenant column at all, so this
    is added by the extraction rather than ported by it."""
    assert not table.c.tenant_id.nullable
    composites = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("tenant_id", "id") in composites


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_the_migration_forces_rls_and_a_tenant_policy(table: str) -> None:
    sql = "".join(path.read_text(encoding="utf-8") for path in MIGRATIONS)
    assert f"ALTER TABLE mod_imports.{table} ENABLE ROW LEVEL SECURITY;" in sql
    assert f"ALTER TABLE mod_imports.{table} FORCE ROW LEVEL SECURITY;" in sql
    assert f"CREATE POLICY {table}_tenant_isolation" in sql
    assert "tenant_id = public.app_current_tenant_id()" in sql


@pytest.mark.parametrize("migration", ("im_0002_modes_cancel_claims",))
def test_every_table_the_backfill_unforces_is_forced_again(migration: str) -> None:
    sql = (PACKAGE / f"migrations/versions/{migration}.py").read_text("utf-8")
    upgrade = sql.split("def downgrade", 1)[0]
    for table in ("import_runs", "import_partitions"):
        off = upgrade.index(f"mod_imports.{table} NO FORCE ROW LEVEL SECURITY")
        assert upgrade.index(f"mod_imports.{table} FORCE ROW LEVEL SECURITY", off)


@pytest.mark.parametrize(
    "migration",
    (
        "im_0001_import_runs",
        "im_0002_modes_cancel_claims",
        "im_0003_run_memory",
    ),
)
def test_the_migration_names_its_schema_in_every_raw_statement(
    migration: str,
) -> None:
    """D1: module SQL is fully qualified, never dependent on `search_path`.

    Also the reason the RLS block is written out per table instead of looped —
    a schema name assembled at runtime is one the composed gate cannot read.
    """
    path = PACKAGE / f"migrations/versions/{migration}.py"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        is_execute = (
            isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "execute"
        )
        if not is_execute:
            continue
        statement = node.args[0]
        assert isinstance(statement, ast.Constant), (
            f"line {node.lineno}: op.execute() must take a literal string so the "
            "composed migration gate can read the schema it names"
        )
        assert "mod_imports" in statement.value


def test_the_migration_gate_can_resolve_every_inline_fk_referent() -> None:
    """A qualified f-string is valid SQL but opaque to the static gate."""
    record = scan_revision_file(MIGRATION, MIGRATION.parent)
    assert record is not None
    assert "ForeignKeyConstraint(referent)" not in record.unqualified_ops


def test_the_inline_fk_guard_is_sensitive(tmp_path: pathlib.Path) -> None:
    planted = tmp_path / "im_0001_bad.py"
    planted.write_text(
        "revision = 'im_0001_bad'\n"
        "down_revision = None\n"
        "branch_labels = ('imports',)\n"
        "depends_on = None\n"
        "def upgrade():\n"
        "    op.create_table('rows', "
        "sa.ForeignKeyConstraint(['run_id'], ['import_runs.id']), "
        "schema='mod_imports')\n",
        encoding="utf-8",
    )
    record = scan_revision_file(planted, tmp_path)
    assert record is not None
    assert "ForeignKeyConstraint(referent)" in record.unqualified_ops


# ── allocation and composition ──────────────────────────────────────────────


def test_the_manifest_matches_its_immutable_ledger_row() -> None:
    assert module.migration_owner() == IMPORTS_MIGRATION_OWNER
    assert IMPORTS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert IMPORTS_MIGRATION_OWNER.db_schema == "mod_imports"
    assert IMPORTS_MIGRATION_OWNER.prefix == "im"


def test_the_manifest_declares_exactly_the_tables_the_models_define() -> None:
    registry = NamespaceRegistry.from_manifests([module])
    assert registry.declared_tables("mod_imports") == frozenset(TENANT_TABLES)
    assert {
        ImportCancelRequest.__tablename__,
        ImportMatching.__tablename__,
        ImportRun.__tablename__,
        ImportRunRow.__tablename__,
        ImportPartition.__tablename__,
    } == set(TENANT_TABLES)


def test_no_platform_plane_is_declared() -> None:
    """ADR-0023 requires both planes to be DECLARED where both exist. The audit
    found no control-plane import capability anywhere in the fleet, and a plane
    no product uses would be declared rather than discovered."""
    registry = NamespaceRegistry.from_manifests([module])
    assert registry.declared_platform_tables("mod_imports") == frozenset()
    assert module.platform_tables == ()


def test_the_revision_id_matches_this_lineage() -> None:
    revision = next(
        node.value.value
        for node in ast.parse(MIGRATION.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and getattr(node.targets[0], "id", "") == "revision"
    )
    assert revision_id_pattern("im").match(revision)


def test_the_module_does_not_import_the_kernels_db_module() -> None:
    """`dotmac_kernel.db` builds an engine at import time, so importing it would
    make a configured database URL a prerequisite for merely importing this
    package — and a module that cannot be imported cannot be inspected by any
    of the gates above."""
    for path in PACKAGE.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                assert node.module != "dotmac_kernel.db", path
            elif isinstance(node, ast.Import):
                assert all(alias.name != "dotmac_kernel.db" for alias in node.names)


def test_the_release_floor_is_the_kernel_that_allocated_the_schema() -> None:
    manifest = tomllib.loads(
        (PACKAGE.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["tool"]["poetry"]["dependencies"]["dotmac-kernel"] == ">=0.1.0a115"


def test_every_exported_name_resolves() -> None:
    for name in dotmac_imports.__all__:
        assert hasattr(dotmac_imports, name), name
    assert len(set(dotmac_imports.__all__)) == len(dotmac_imports.__all__)


def test_no_page_or_api_gives_up_a_run() -> None:
    """`give_up_run` asks nobody's right: only a background worker may call it."""
    repo = PACKAGE.parents[3]
    web_names = {"api", "web", "routes", "routers", "views", "endpoints", "pages"}
    offenders = []
    for root in (repo / "app", repo / "packages"):
        assert root.is_dir()
        for path in root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            if "give_up_run" not in source or path.is_relative_to(PACKAGE):
                continue
            parts = {*path.relative_to(repo).parts[:-1], path.stem}
            if parts & web_names or "APIRouter" in source:
                offenders.append(str(path.relative_to(repo)))
    assert offenders == []
    # The module's own routes are in web.py alone, and name no giving up.
    for path in PACKAGE.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert path.name == "web.py" or "APIRouter" not in source, path
        if path.name in ("web.py", "pages.py"):
            assert "give_up_run" not in source and "fail_run" not in source, path


def test_every_setting_is_on_the_imports_settings_page() -> None:
    """The page check covers this module: without the page a setting is loose."""
    limits = (ATOMIC_MAX_ROWS, GOOD_ROWS_MAX_ROWS, NO_PROGRESS_MINUTES)
    numbers = (*limits, KEEP_FILE_DAYS, UNMATCHED_DAYS)
    refs = [
        (str(spec.domain), spec.key) for spec in (*numbers, DATE_ORDER, DECIMAL_SIGN)
    ]
    # The uploaded file's rules live in the files area, declared by its use.
    refs += [
        ("files", f"imports.source.{name}")
        for name in ("extensions", "max_bytes", "csv_refuse_formulas", "csv_encodings")
    ]
    assert module.settings_exempt == ()
    assert undeclared_settings([module], set(refs)) == []
    bare = dataclasses.replace(module, settings_pages=())
    assert sorted(undeclared_settings([bare], set(refs))) == sorted(refs)
    # The files module lends its area; its own page is not this test's subject.
    files_area = dataclasses.replace(
        files_module, settings_pages=(), settings_exempt=()
    )
    pages = validate_settings_pages(
        [files_area, module],
        groups=None,
        permissions=PermissionCatalogue.from_manifests((files_module, module)),
        flags=FlagCatalogue.from_manifests((files_module, module)),
        registered_settings=set(refs),
    )
    (page,) = (p for p in pages.pages() if p.code == "imports.general")
    widgets = ["number"] * len(numbers) + ["choice", "choice"]
    widgets += ["list_of_values", "number", "switch", "list_of_values"]
    assert [(f.ref, f.widget) for f in page.fields] == list(
        zip(refs, widgets, strict=True)
    )
    # The bounds are the setting's own; a page field declares none.
    for spec in limits[:2]:
        assert (spec.min_value, spec.max_value) == (1, DEFAULT_MAX_ROWS)
    assert (NO_PROGRESS_MINUTES.min_value, NO_PROGRESS_MINUTES.max_value) == (1, 1440)
    assert [spec.default for spec in limits] == [300, 5000, 10]


def test_stored_rows_are_reloaded_in_one_place() -> None:
    """A reload drops changes that were not written yet, and the Kernel's
    sessions write none by themselves. `stored` writes them first."""
    package = pathlib.Path(dotmac_imports.__file__).parent
    reloads = re.compile(r"populate_existing|\.refresh\(")
    elsewhere = sorted(
        path.name
        for path in package.glob("*.py")
        if path.name != "stored.py" and reloads.search(path.read_text("utf-8"))
    )
    assert elsewhere == []
