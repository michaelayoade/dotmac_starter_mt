"""Structural canaries for the reusable projects module (ADR-0051)."""

from __future__ import annotations

import ast
import inspect
import re
import tomllib
from pathlib import Path

from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER, PROJECTS_MIGRATION_OWNER
from dotmac_projects import models, service
from dotmac_projects.manifest import module

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "packages/dotmac-projects"
MODULE_ROOT = Path(inspect.getfile(service)).parent
MIGRATION = MODULE_ROOT / "migrations/versions/pj_0001_projects.py"
COMMENTS_MIGRATION = MODULE_ROOT / "migrations/versions/pj_0002_project_comments.py"
DEFINITIONS_MIGRATION = MODULE_ROOT / "migrations/versions/pj_0003_definitions.py"
ADDED_TABLES = (
    "project_job_papers",
    "project_members",
    "project_offers",
    "project_shares",
)
# pj_0001 gives app_user full rights on its tables; comments are tighter and are
# checked in their own migration below.
COMMENT_TABLES = ("project_comments",)
FIRST_MIGRATION_TABLES = tuple(
    table
    for table in models.TENANT_TABLES
    if table not in (*COMMENT_TABLES, *ADDED_TABLES)
)


def test_manifest_matches_the_immutable_namespace_allocation() -> None:
    assert PROJECTS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.short_code == PROJECTS_MIGRATION_OWNER.owner == "projects"
    assert module.migration_prefix == PROJECTS_MIGRATION_OWNER.prefix == "pj"
    assert module.migration_branch == PROJECTS_MIGRATION_OWNER.branch_label
    assert models.SCHEMA == PROJECTS_MIGRATION_OWNER.db_schema == "mod_projects"


def test_the_module_is_tenant_only_and_declares_every_owned_table() -> None:
    assert module.tables == models.TENANT_TABLES
    assert module.tables
    assert module.platform_tables == ()


def test_every_table_is_tenant_scoped_and_every_internal_fk_carries_tenant() -> None:
    for model in models.TENANT_MODELS:
        tenant = model.__table__.c["tenant_id"]
        assert tenant.nullable is False, model.__name__
        for constraint in model.__table__.foreign_key_constraints:
            targets = {element.target_fullname for element in constraint.elements}
            if any(target.startswith(f"{models.SCHEMA}.") for target in targets):
                assert "tenant_id" in constraint.column_keys, (
                    f"{model.__name__}.{constraint.name} omits tenant_id"
                )


def test_parent_and_dependency_foreign_keys_keep_tasks_in_one_project() -> None:
    task = models.ProjectTask.__table__
    parent = next(
        constraint
        for constraint in task.foreign_key_constraints
        if constraint.name == "fk_project_tasks_parent"
    )
    assert tuple(parent.column_keys) == ("tenant_id", "project_id", "parent_task_id")

    dependency = models.ProjectTaskDependency.__table__
    for name in ("fk_task_dependencies_task", "fk_task_dependencies_predecessor"):
        constraint = next(
            item for item in dependency.foreign_key_constraints if item.name == name
        )
        assert tuple(constraint.column_keys[:2]) == ("tenant_id", "project_id")


def test_product_meaning_does_not_leak_into_the_shared_schema() -> None:
    forbidden = {
        "subscriber_id",
        "customer_id",
        "lead_id",
        "quote_id",
        "sales_order_id",
        "work_order_id",
        "ticket_id",
        "business_unit_id",
        "cost_center_id",
        "budget_amount",
        "actual_cost",
        "project_type",
        "region",
    }
    for model in models.TENANT_MODELS:
        leaked = forbidden & set(model.__table__.c.keys())
        assert not leaked, f"{model.__name__} owns product columns {sorted(leaked)}"


def test_the_package_imports_no_product_or_sibling_module() -> None:
    forbidden_roots = {
        "app",
        "dotmac_sub",
        "dotmac_erp",
        "dotmac_crm",
        "dotmac_ticketing",
        "dotmac_numbering",
        "dotmac_approvals",
    }
    for path in MODULE_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots = {node.module.split(".")[0]}
            else:
                continue
            assert not roots & forbidden_roots, (
                f"{path.name}: {roots & forbidden_roots}"
            )


def test_services_flush_but_never_own_the_transaction() -> None:
    source = (MODULE_ROOT / "service.py").read_text(encoding="utf-8")
    for forbidden in (
        ".commit(",
        ".rollback(",
        "SessionLocal(",
        "sessionmaker(",
    ):
        assert forbidden not in source
    assert ".flush(" in source


def test_the_migrations_between_them_cover_every_table() -> None:
    assert set(FIRST_MIGRATION_TABLES) | set(COMMENT_TABLES) | set(ADDED_TABLES) == set(
        models.TENANT_TABLES
    )
    assert not set(FIRST_MIGRATION_TABLES) & set(COMMENT_TABLES)


def test_the_contractor_paper_table_is_tenant_isolated() -> None:
    source = (MODULE_ROOT / "migrations/versions/pj_0012_contractor_view.py").read_text(
        encoding="utf-8"
    )
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "app_current_tenant_id()" in source and "TO app_user" in source


def test_the_migration_enables_and_forces_rls_on_every_table() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    for table in FIRST_MIGRATION_TABLES:
        qualified = f"mod_projects.{table}"
        assert f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY;" in source
        assert f"ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY;" in source
        assert f"ON {qualified}" in source
        assert (
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {qualified} TO app_user;"
            in source
        )


def test_the_root_revision_declares_and_verifies_its_prerequisites() -> None:
    tree = ast.parse(MIGRATION.read_text(encoding="utf-8"))
    requires = next(
        tuple(ast.literal_eval(node.value))
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "REQUIRES"
    )
    assert set(requires) < set(module.requires)
    assert "party_person_catalog.v1" in module.requires
    source = MIGRATION.read_text(encoding="utf-8")
    assert "depends_on = resolve_depends_on(REQUIRES)" in source
    assert "require_prerequisites(op.get_bind(), REQUIRES)" in source


def test_distribution_runtime_and_dossier_versions_agree() -> None:
    manifest = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())
    declared = manifest["tool"]["poetry"]["version"]

    import dotmac_projects

    assert dotmac_projects.__version__ == declared
    assert dossier["package"] == "dotmac-projects"
    assert dossier["status"] == "audit-complete"
    assert dossier["source_mode"] == "product-first"
    assert dossier["contract_consumers"] == []
    assert dossier["candidate_consumers"] == ["dotmac_sub", "dotmac_erp"]


def test_the_added_table_is_tenant_isolated() -> None:
    source = DEFINITIONS_MIGRATION.read_text(encoding="utf-8")
    table = "mod_projects.project_members"
    assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in source
    assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in source
    assert f"ON {table}" in source
    assert "require_prerequisites(op.get_bind(), REQUIRES)" in source


def _comments_source() -> str:
    return COMMENTS_MIGRATION.read_text(encoding="utf-8")


def test_the_comments_migration_chains_from_the_first_and_fits_the_id_limit() -> None:
    tree = ast.parse(_comments_source())
    values = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
    }
    assert values["revision"] == "pj_0002_project_comments"
    assert len(values["revision"]) <= 32
    assert values["down_revision"] == "pj_0001_projects"
    assert values["branch_labels"] is None


def test_the_comments_migration_enables_and_forces_rls_with_the_tenant_policy() -> None:
    source = _comments_source()
    assert "ALTER TABLE {_QUALIFIED} ENABLE ROW LEVEL SECURITY;" in source
    assert "ALTER TABLE {_QUALIFIED} FORCE ROW LEVEL SECURITY;" in source
    assert 'f"{_SCHEMA}.{_TABLE}"' in source
    assert "CREATE POLICY {_TABLE}_tenant_isolation ON {_QUALIFIED}" in source
    assert "USING (tenant_id = public.app_current_tenant_id())" in source
    assert "WITH CHECK (tenant_id = public.app_current_tenant_id())" in source


def test_comment_rights_are_revoked_first_then_granted_exactly() -> None:
    source = _comments_source()
    upgrade = source.split("def upgrade")[1].split("def downgrade")[0]
    revoke = upgrade.index(
        "REVOKE ALL ON {_QUALIFIED} FROM PUBLIC, app_user, platform_api;"
    )
    grant_rows = upgrade.index("GRANT SELECT, INSERT ON {_QUALIFIED} TO app_user;")
    grant_columns = upgrade.index("GRANT UPDATE ({', '.join(_UPDATABLE)})")
    assert revoke < grant_rows < grant_columns
    assert not re.search(r"GRANT[^;]*\b(DELETE|TRUNCATE|ALL)\b", upgrade, re.I)
    assert not re.search(r"GRANT[^;]*TO (PUBLIC|platform_api)", upgrade, re.I)
    tree = ast.parse(source)
    updatable = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "_UPDATABLE"
    )
    assert updatable == ("body", "withdrawn_at", "withdrawn_by_id", "updated_at")


def test_the_comments_migration_never_names_the_removal_word_before_downgrade() -> None:
    before_downgrade = _comments_source().split("def downgrade")[0]
    assert not re.search(r"\bDELETE\b", before_downgrade, re.I)


def test_the_comment_guard_is_a_plain_pinned_update_only_trigger() -> None:
    source = _comments_source()
    assert "SECURITY DEFINER" not in source.upper()
    assert "SET search_path = pg_catalog, pg_temp" in source
    assert "REVOKE ALL ON FUNCTION {_FUNCTION}() FROM PUBLIC;" in source
    assert "BEFORE UPDATE ON {_QUALIFIED} " in source
    assert "UPDATE OR DELETE" not in source.upper()
    assert source.count("CREATE FUNCTION") == 1
    # Its messages must never carry the comment text.
    for message in re.findall(r"RAISE EXCEPTION '([^']*)'", source):
        assert "%" not in message


def test_the_comments_downgrade_fails_closed_and_refuses_while_rows_exist() -> None:
    down = _comments_source().split("def downgrade")[1]
    assert "'row_security', 'off'" in down
    assert down.index("'row_security', 'off'") < down.index("LOCK TABLE")
    assert "RuntimeError" in down
    assert down.index("RuntimeError") < down.index("drop_table")


def test_the_frozen_migration_checks_equal_the_model_today() -> None:
    import importlib

    migration = importlib.import_module(
        "dotmac_projects.migrations.versions.pj_0002_project_comments"
    )
    assert migration.COMMENT_BODY_CHECK == models.COMMENT_BODY_CHECK
    assert migration.COMMENT_WITHDRAWN_CHECK == models.COMMENT_WITHDRAWN_CHECK
    model_columns = set(models.ProjectComment.__table__.c.keys())
    assert set(migration._UPDATABLE) <= model_columns


def test_the_comment_model_pins_its_subject_and_leaves_the_flag_undefaulted() -> None:
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateTable

    table = models.ProjectComment.__table__
    foreign = {
        constraint.name: tuple(constraint.column_keys)
        for constraint in table.foreign_key_constraints
    }
    assert foreign["fk_project_comments_project"] == ("tenant_id", "project_id")
    assert foreign["fk_project_comments_task"] == (
        "tenant_id",
        "project_id",
        "task_id",
    )
    for constraint in table.foreign_key_constraints:
        assert {element.ondelete for element in constraint.elements} == {"CASCADE"}
    assert table.c["is_internal"].default is None
    assert table.c["is_internal"].server_default is None
    assert table.c["project_id"].nullable and table.c["task_id"].nullable
    assert table.c["author_id"].nullable and not table.c["author_id"].foreign_keys
    # The PostgreSQL-only body check is on the model, and only for PostgreSQL.
    pg_ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
    lite_ddl = str(CreateTable(table).compile(dialect=sqlite.dialect()))
    assert "ck_project_comments_body" in pg_ddl
    assert "ck_project_comments_body" not in lite_ddl
    assert "ck_project_comments_withdrawn" in lite_ddl


def test_comment_text_is_kept_out_of_reprs_and_errors() -> None:
    import dataclasses
    from uuid import uuid4

    from dotmac_projects.contracts import CommentCreate, CommentRecord

    command = CommentCreate(
        project_id=uuid4(), body="secret words", is_internal=False, author_id=None
    )
    assert "secret words" not in repr(command)
    fields = {field.name: field for field in dataclasses.fields(CommentRecord)}
    assert fields["body"].repr is False
    source = (MODULE_ROOT / "service.py").read_text(encoding="utf-8")
    assert "hide_parameters = True" in source
    assert "logging" not in source and "logger" not in source


def test_erase_permission_is_declared_and_checked_before_any_read() -> None:
    from dotmac_projects.contracts import COMMENT_ERASE_PERMISSION

    assert COMMENT_ERASE_PERMISSION == "projects.comment.erase"
    declared = {spec.code: spec for spec in module.permissions}
    assert COMMENT_ERASE_PERMISSION in declared
    assert tuple(declared[COMMENT_ERASE_PERMISSION].default_roles) == ("admin",)
    source = (MODULE_ROOT / "service.py").read_text(encoding="utf-8")
    body = source.split("def withdraw_comment")[1].split("def list_comments")[0]
    # The check precedes the first read or write.
    assert body.index("permissions.holds(") < body.index("select(ProjectComment)")
    assert body.index("permissions is None") < body.index("select(ProjectComment)")
    assert "COMMENT_ERASE_PERMISSION" in body
