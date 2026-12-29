"""Add "year and month together" to the series format, off by default.

Existing rows keep their format. The setting shapes what a number looks like,
so both freeze triggers of each plane take it into account. Released nu_0001
and nu_0002 bytes are unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nu_0003_join_year_month"
down_revision = "nu_0002_replacement_domains"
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
_COLUMN = "join_year_month"
_IDENTITY = (
    "prefix",
    "suffix",
    "separator",
    "min_digits",
    "include_year",
    "year_digits",
    "include_month",
    "join_year_month",
    "reset_policy",
)


def _row(alias: str, columns: tuple[str, ...]) -> str:
    return ", ".join(f"{alias}.{column}" for column in columns)


def _history_freeze_sql(tenant: bool) -> str:
    """nu_0001's freeze of a used series, with the new column."""
    name = (
        "refuse_tenant_identity_change"
        if tenant
        else ("refuse_platform_identity_change")
    )
    counters = "series_counters" if tenant else "platform_series_counters"
    receipts = "allocation_receipts" if tenant else "platform_allocation_receipts"
    table = "number_series" if tenant else "platform_number_series"
    counter_scope = "c.tenant_id = NEW.tenant_id AND " if tenant else ""
    receipt_scope = "r.tenant_id = NEW.tenant_id AND " if tenant else ""
    return f"""
    CREATE OR REPLACE FUNCTION mod_numbering.{name}() RETURNS trigger AS $$
    BEGIN
        IF ({_row("NEW", _IDENTITY)})
           IS NOT DISTINCT FROM ({_row("OLD", _IDENTITY)}) THEN
            RETURN NEW;
        END IF;
        IF EXISTS (
            SELECT 1 FROM mod_numbering.{counters} c
             WHERE {counter_scope}c.series_code = NEW.series_code
            UNION ALL
            SELECT 1 FROM mod_numbering.{receipts} r
             WHERE {receipt_scope}r.series_code = NEW.series_code
        ) THEN
            RAISE EXCEPTION
                'mod_numbering.{table} identity fields are frozen once the '
                'series has allocated (series_code=%)', NEW.series_code
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql;
    """  # noqa: S608


def _strict_freeze_sql(tenant: bool) -> str:
    """nu_0002's freeze of a strict series, with the new column."""
    name = "freeze_strict_tenant_series" if tenant else "freeze_strict_platform_series"
    configured = ("id", "series_code", *_IDENTITY, "start_value")
    identity: tuple[str, ...] = (*configured, "strict_identity", "domain_code")
    if tenant:
        identity = (*identity, "tenant_id")
    enrollment_scope = (
        " OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id" if tenant else ""
    )
    return f"""
    CREATE OR REPLACE FUNCTION mod_numbering.{name}() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.strict_identity THEN
                RAISE EXCEPTION 'strict numbering identities cannot be deleted'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN OLD;
        END IF;
        IF OLD.strict_identity AND ({_row("NEW", identity)})
           IS DISTINCT FROM ({_row("OLD", identity)}) THEN
            RAISE EXCEPTION 'strict numbering identity is immutable from creation'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NOT OLD.strict_identity AND NEW.strict_identity AND (
            ({_row("NEW", configured)})
            IS DISTINCT FROM
            ({_row("OLD", configured)}){enrollment_scope}) THEN
            RAISE EXCEPTION 'enrollment cannot change numbering configuration'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql;
    """


def _upgrade_plane(table: str, *, tenant: bool) -> None:
    op.add_column(
        table,
        sa.Column(_COLUMN, sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        f"ck_{table}_{_COLUMN}",
        table,
        "join_year_month = 0 OR "
        "(join_year_month = 1 AND include_year = 1 AND include_month = 1)",
        schema=_SCHEMA,
    )
    op.execute(_history_freeze_sql(tenant))
    op.execute(_strict_freeze_sql(tenant))


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT in planes:
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)
        _upgrade_plane("number_series", tenant=True)
    if ModulePlane.PLATFORM in planes:
        require_prerequisites(op.get_bind(), PLATFORM_REQUIRES)
        _upgrade_plane("platform_number_series", tenant=False)


def downgrade() -> None:
    raise RuntimeError(
        "Dropping the column would change what a series that uses it gives next."
    )
