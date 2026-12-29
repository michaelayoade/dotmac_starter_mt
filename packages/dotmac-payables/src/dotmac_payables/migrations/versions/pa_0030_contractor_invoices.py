"""A contractor's own invoice between two applications: entered and approved
where the work is, kept as an offer where it is paid, and what is answered.

Revision ID: pa_0030_contractor_invoices
Revises: pa_0029_kept_press
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pa_0030_contractor_invoices"
down_revision = "pa_0029_kept_press"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)
_SHARES = ("contractor_invoice_shares", "invoice_answer_shares")


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _table(name: str, *parts: Any, grants: str, created: bool = True) -> None:
    op.create_table(
        name,
        *parts,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *((_stamp("created_at"),) if created else ()),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "id",
            name=f"uq_{name}_tenant_id_id" if created else f"uq_{name}_id",
        ),
        schema=_S,
    )
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT {grants} ON {where} TO app_user")


def _link(table: str, column: str, target: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_{column}",
        table,
        target,
        ["tenant_id", column],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{table}_{column}", table, ["tenant_id", column], schema=_S)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    keep = "SELECT, INSERT, UPDATE"
    _table(
        "contractor_invoices",
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("their_number", sa.String(120), nullable=False),
        sa.Column("number_key", sa.String(125), nullable=False, server_default=""),
        sa.Column("billed_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        sa.Column("tax", _FIGURE),
        sa.Column("what_for", sa.String(500), nullable=False),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("over_reason", sa.String(300)),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.Column("approval", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("application", sa.String(120)),
        sa.Column("answer", sa.String(12)),
        sa.Column("answer_why", sa.String(300)),
        sa.Column("bill_number", sa.String(60)),
        sa.Column("billed", _FIGURE),
        sa.Column("tax_billed", _FIGURE),
        sa.Column("paid", _FIGURE),
        sa.Column("withheld", _FIGURE),
        sa.Column("open_amount", _FIGURE),
        sa.Column("paid_on", sa.Date()),
        sa.CheckConstraint(
            "status IN ('draft', 'approved', 'cancelled')",
            name="ck_contractor_invoices_status",
        ),
        grants=keep,
    )
    op.create_index(
        "uq_contractor_invoices_number",
        "contractor_invoices",
        ["tenant_id", "supplier", "number_key"],
        unique=True,
        schema=_S,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )
    _table(
        "contractor_invoice_work",
        sa.Column("invoice", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("work", sa.Uuid(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False, server_default=sa.true()),
        grants="SELECT, INSERT, UPDATE, DELETE",
    )
    _link("contractor_invoice_work", "invoice", "contractor_invoices")
    op.create_index(
        "uq_contractor_invoice_work_live",
        "contractor_invoice_work",
        ["tenant_id", "work"],
        unique=True,
        schema=_S,
        postgresql_where=sa.text("live"),
    )
    _table(
        "invoice_offers",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("mark", sa.String(128), nullable=False, server_default=""),
        sa.Column("their_number", sa.String(120), nullable=False),
        sa.Column("contractor", sa.String(80), nullable=False),
        sa.Column("project", sa.String(80)),
        sa.Column("works", sa.JSON(), nullable=False),
        sa.Column("supplier", sa.Uuid()),
        sa.Column("billed_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        sa.Column("tax", _FIGURE, nullable=False),
        sa.Column("what_for", sa.String(500), nullable=False),
        sa.Column("over_reason", sa.String(300)),
        sa.Column("approval", sa.Integer(), nullable=False),
        sa.Column("standing", sa.String(7), nullable=False, server_default="waiting"),
        sa.Column("why", sa.String(300)),
        sa.Column("waits", sa.String(300)),
        sa.Column("note", sa.String(300)),
        sa.Column("file_note", sa.String(300)),
        sa.Column("bill_id", sa.Uuid()),
        sa.Column("bill_number", sa.String(60)),
        sa.Column("files_named", sa.JSON(), nullable=False),
        sa.Column("files_taken", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "application", "other_id", name="uq_invoice_offers_sender"
        ),
        sa.CheckConstraint(
            "standing IN ('waiting', 'on_bill', 'refused')",
            name="ck_invoice_offers_standing",
        ),
        grants=keep,
    )
    _table(
        "contractor_invoice_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("number", sa.String(120), nullable=False),
        sa.Column("contractor", sa.Uuid(), nullable=False),
        sa.Column("billed_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net", _FIGURE, nullable=False),
        sa.Column("tax", _FIGURE, nullable=False),
        sa.Column("what_for", sa.String(500), nullable=False),
        sa.Column("project", sa.Uuid()),
        sa.Column("works", sa.JSON(), nullable=False),
        sa.Column("approval", sa.Integer(), nullable=False),
        sa.Column("over_reason", sa.String(300)),
        sa.Column("answered", sa.String(12)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        grants=keep,
        created=False,
    )
    _table(
        "invoice_answer_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("invoice", sa.String(80), nullable=False),
        sa.Column("approval", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("why", sa.String(300)),
        sa.Column("bill", sa.String(60)),
        sa.Column("billed", _FIGURE),
        sa.Column("tax", _FIGURE),
        sa.Column("paid", _FIGURE),
        sa.Column("withheld", _FIGURE),
        sa.Column("open_amount", _FIGURE),
        sa.Column("paid_on", sa.Date()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        grants=keep,
        created=False,
    )
    for table in _SHARES:
        for statement in stamping_trigger_ddl(table, schema=_S):
            op.execute(statement)


def downgrade() -> None:
    for table in (
        "invoice_answer_shares",
        "contractor_invoice_shares",
        "invoice_offers",
        "contractor_invoice_work",
        "contractor_invoices",
    ):
        op.drop_table(table, schema=_S)
