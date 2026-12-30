"""Later formats of a used series, and who moved a counter.

A series row stays frozen once used. Its later formats go into a table of their
own, append-only, so the numbers already given keep the format they were given
in. A strict series has none: the database refuses it too. Nothing existing is
changed, and the previous code runs on this schema while no series has a later
format.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nu_0004_series_formats"
down_revision = "nu_0003_join_year_month"
branch_labels = None
MODULE_CODE = "numbering"
COMMON_REQUIRES = ("module_database_roles.v1", "idempotency_ledger.v1")
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES
depends_on = resolve_depends_on(
    COMMON_REQUIRES,
    module=MODULE_CODE,
    tenant=TENANT_REQUIRES,
    platform=PLATFORM_REQUIRES,
)
_SCHEMA = "mod_numbering"
_TENANT_IMMUTABLE = ("series_formats",)
_PLATFORM_IMMUTABLE = ("platform_series_formats",)


def _columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("series_code", sa.String(80), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("withdraws", sa.Integer(), nullable=True),
        sa.Column("prefix", sa.String(32), nullable=False),
        sa.Column("suffix", sa.String(32), nullable=False),
        sa.Column("separator", sa.String(8), nullable=False),
        sa.Column("min_digits", sa.Integer(), nullable=False),
        sa.Column("include_year", sa.Integer(), nullable=False),
        sa.Column("year_digits", sa.Integer(), nullable=False),
        sa.Column("include_month", sa.Integer(), nullable=False),
        sa.Column("join_year_month", sa.Integer(), nullable=False),
        sa.Column("reset_policy", sa.String(16), nullable=False),
        sa.Column("start_value", sa.BigInteger(), nullable=False),
        sa.Column("changed_by", sa.String(255), nullable=False),
        sa.Column("changed_by_name", sa.String(255), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def _checks(table: str) -> list[sa.CheckConstraint]:
    """The same rules the series row has."""
    rules = {
        "revision": "revision >= 1",
        "withdraws": "withdraws IS NULL OR withdraws < revision",
        "min_digits": "min_digits BETWEEN 1 AND 18",
        "year_digits": "year_digits IN (2, 4)",
        "start_value": "start_value >= 1",
        "reset_policy": "reset_policy IN ('never', 'yearly', 'monthly')",
        "yearly_prints_year": "reset_policy <> 'yearly' OR include_year = 1",
        "monthly_prints_month": (
            "reset_policy <> 'monthly' OR (include_year = 1 AND include_month = 1)"
        ),
        "month_needs_year": "include_month = 0 OR include_year = 1",
        "join_year_month": (
            "join_year_month = 0 OR "
            "(join_year_month = 1 AND include_year = 1 AND include_month = 1)"
        ),
    }
    return [
        sa.CheckConstraint(rule, name=f"ck_{table}_{name}")
        for name, rule in rules.items()
    ]


def _protect(table: str, series: str, *, tenant: bool) -> None:
    op.execute(
        f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE "
        f"ON mod_numbering.{table} FOR EACH ROW "
        "EXECUTE FUNCTION mod_numbering.refuse_mutation();"
    )
    same_tenant = "s.tenant_id = NEW.tenant_id AND " if tenant else ""
    op.execute(
        f"""
        CREATE FUNCTION mod_numbering.refuse_strict_{table}() RETURNS trigger AS $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_numbering.{series} s
                 WHERE {same_tenant}s.series_code = NEW.series_code
                   AND s.strict_identity
            ) THEN
                RAISE EXCEPTION 'strict numbering identity has one format'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """  # noqa: S608
    )
    op.execute(
        f"CREATE TRIGGER {table}_not_strict BEFORE INSERT ON mod_numbering.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION mod_numbering.refuse_strict_{table}();"
    )
    if tenant:
        op.execute(f"ALTER TABLE mod_numbering.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_numbering.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_numbering.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        roles = "app_user, platform_api"
    else:
        op.execute(f"REVOKE ALL ON mod_numbering.{table} FROM app_user;")
        roles = "platform_api, app_admin"
    op.execute(f"GRANT SELECT, INSERT ON mod_numbering.{table} TO {roles};")


def _upgrade_tenant_plane() -> None:
    for table in _TENANT_IMMUTABLE:
        op.create_table(
            table,
            sa.Column("tenant_id", sa.Uuid(), nullable=False),
            *_columns(),
            sa.ForeignKeyConstraint(
                ["tenant_id"],
                ["public.tenants.id"],
                ondelete="CASCADE",
                name=f"fk_{table}_tenant",
            ),
            sa.ForeignKeyConstraint(
                ["tenant_id", "series_code"],
                [
                    "mod_numbering.number_series.tenant_id",
                    "mod_numbering.number_series.series_code",
                ],
                name=f"fk_{table}_series",
            ),
            sa.UniqueConstraint(
                "tenant_id", "series_code", "revision", name=f"uq_{table}_revision"
            ),
            *_checks(table),
            schema=_SCHEMA,
        )
        _protect(table, "number_series", tenant=True)
    op.add_column(
        "series_repairs", sa.Column("repaired_by_name", sa.String(255)), schema=_SCHEMA
    )
    op.create_index(
        "ix_allocation_receipts_last",
        "allocation_receipts",
        ["tenant_id", "series_code", "allocated_at"],
        schema=_SCHEMA,
    )


def _upgrade_platform_plane() -> None:
    for table in _PLATFORM_IMMUTABLE:
        op.create_table(
            table,
            *_columns(),
            sa.ForeignKeyConstraint(
                ["series_code"],
                ["mod_numbering.platform_number_series.series_code"],
                name=f"fk_{table}_series",
            ),
            sa.UniqueConstraint("series_code", "revision", name=f"uq_{table}_revision"),
            *_checks(table),
            schema=_SCHEMA,
        )
        _protect(table, "platform_number_series", tenant=False)
    op.add_column(
        "platform_series_repairs",
        sa.Column("repaired_by_name", sa.String(255)),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_platform_allocation_receipts_last",
        "platform_allocation_receipts",
        ["series_code", "allocated_at"],
        schema=_SCHEMA,
    )


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT in planes:
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)
        _upgrade_tenant_plane()
    if ModulePlane.PLATFORM in planes:
        require_prerequisites(op.get_bind(), PLATFORM_REQUIRES)
        _upgrade_platform_plane()


def downgrade() -> None:
    raise RuntimeError(
        "Dropping the later formats would change what a series that has one gives next."
    )
