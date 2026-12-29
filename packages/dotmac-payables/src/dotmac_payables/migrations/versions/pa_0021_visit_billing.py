"""Contractors' approved visits: the register of work billed once, what a person
answered about a bill, our own visit sheet and a supplier's leave to book it.

Revision ID: pa_0021_visit_billing
Revises: pa_0020_advance_tax_release
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0021_visit_billing"
down_revision = "pa_0020_advance_tax_release"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _common(table: str) -> tuple[Any, ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def _fence(table: str) -> None:
    where = f"{_S}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "supplier_terms",
        sa.Column(
            "books_sheet", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_S,
    )
    op.add_column(
        "supplier_bills",
        sa.Column(
            "visit_sheet", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_S,
    )
    op.add_column("supplier_bills", sa.Column("sheet_number", sa.String(60)), schema=_S)
    op.create_table(
        "supplier_visits",
        sa.Column("visit_id", sa.Uuid(), nullable=False),
        sa.Column("visit_number", sa.String(60), nullable=False),
        sa.Column("standing", sa.String(12), nullable=False, server_default="waiting"),
        sa.Column("supplier", sa.Uuid()),
        sa.Column("installer", sa.Uuid(), nullable=False),
        sa.Column("visit_day", sa.Date(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("approved", _FIGURE, nullable=False),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("by_hand", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("bill_id", sa.Uuid()),
        sa.Column("line_id", sa.Uuid()),
        *_common("supplier_visits"),
        sa.UniqueConstraint("tenant_id", "visit_id", name="uq_supplier_visits_visit"),
        sa.CheckConstraint(
            "standing IN ('waiting', 'no_payee', 'set_aside', 'drafted', 'billed', "
            "'salary', 'not_approved')",
            name="ck_supplier_visits_standing",
        ),
        schema=_S,
    )
    op.create_index(
        "uq_supplier_visits_line",
        "supplier_visits",
        ["tenant_id", "line_id"],
        unique=True,
        postgresql_where=sa.text("line_id IS NOT NULL"),
        schema=_S,
    )
    op.create_index(
        "ix_supplier_visits_bill",
        "supplier_visits",
        ["tenant_id", "bill_id"],
        schema=_S,
    )
    _fence("supplier_visits")
    op.create_table(
        "supplier_visit_bills",
        sa.Column("bill_id", sa.Uuid(), nullable=False),
        sa.Column("made_digest", sa.String(80)),
        sa.Column("not_for_digest", sa.String(80)),
        sa.Column("not_for_by", sa.String(64)),
        sa.Column("advances_choice", sa.String(8)),
        sa.Column("advances_seen", _FIGURE),
        sa.Column("difference_of", sa.Uuid()),
        sa.Column("difference_credit", sa.Uuid()),
        *_common("supplier_visit_bills"),
        sa.UniqueConstraint("tenant_id", "bill_id", name="uq_supplier_visit_bills"),
        schema=_S,
    )
    _fence("supplier_visit_bills")


def downgrade() -> None:
    op.drop_table("supplier_visit_bills", schema=_S)
    op.drop_table("supplier_visits", schema=_S)
    op.drop_column("supplier_bills", "sheet_number", schema=_S)
    op.drop_column("supplier_bills", "visit_sheet", schema=_S)
    op.drop_column("supplier_terms", "books_sheet", schema=_S)
