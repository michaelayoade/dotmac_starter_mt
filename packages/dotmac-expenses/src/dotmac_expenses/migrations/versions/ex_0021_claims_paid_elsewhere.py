"""An expense claim approved here and paid by another application: who pays,
what finance answered, and the list finance reads; and where it is paid, what was
received, the categories matched and the answers the sender reads.

Revision ID: ex_0021_claims_paid_elsewhere
Revises: ex_0022_other_work
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "ex_0021_claims_paid_elsewhere"
down_revision = "ex_0022_other_work"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_expenses"
_FIGURE = sa.Numeric(20, 6)


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _table(name: str, *parts: Any, created: bool = True) -> None:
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
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _table(
        "expense_claim_money",
        sa.Column("application", sa.String(120)),
        sa.Column("switched_at", sa.DateTime(timezone=True)),
        sa.Column("switched_by", sa.Uuid()),
        sa.UniqueConstraint("tenant_id", name="uq_expense_claim_money_one"),
    )
    _table(
        "expense_claim_sent",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column(
            "only_there", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("answer", sa.String(12)),
        sa.Column("why", sa.String(300)),
        sa.Column("currency_code", sa.String(3)),
        sa.Column("owed", _FIGURE),
        sa.Column("paid", _FIGURE),
        sa.Column("open_amount", _FIGURE),
        sa.Column("paid_on", sa.Date()),
        sa.Column("why_lower", sa.String(500)),
        sa.Column("said_here", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _table(
        "expense_claim_to_pay_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("claimant", sa.String(80), nullable=False),
        sa.Column("approver", sa.String(80), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.String(500), nullable=False),
        sa.Column("claim_date", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("answered", sa.String(12)),
        sa.Column("said_here", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        created=False,
    )
    for statement in stamping_trigger_ddl("expense_claim_to_pay_shares", schema=_S):
        op.execute(statement)
    _table(
        "expense_claim_category_matches",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("other_name", sa.String(160), nullable=False),
        sa.Column("category_id", sa.Uuid()),
        sa.UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_expense_claim_category_matches_theirs",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{_S}.expense_categories.tenant_id", f"{_S}.expense_categories.id"],
            name="fk_expense_claim_category_matches_category",
            ondelete="RESTRICT",
        ),
    )
    _table(
        "expense_claim_receiving",
        sa.Column("mark", sa.String(128), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", name="uq_expense_claim_receiving_one"),
        created=False,
    )
    _table(
        "expense_claims_received",
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("other_id", sa.String(80), nullable=False),
        sa.Column("number", sa.String(80), nullable=False),
        sa.Column("claimant", sa.String(80), nullable=False),
        sa.Column("approver", sa.String(80), nullable=False),
        sa.Column("claimant_party", sa.Uuid()),
        sa.Column("approved_by", sa.Uuid()),
        sa.Column("approver_there", sa.Uuid()),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purpose", sa.String(500), nullable=False),
        sa.Column("claim_day", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("total", _FIGURE, nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("files_named", sa.JSON(), nullable=False),
        sa.Column("files_taken", sa.JSON(), nullable=False),
        sa.Column("file_note", sa.String(300)),
        sa.Column("standing", sa.String(16), nullable=False),
        sa.Column("why", sa.String(300)),
        sa.Column("waits", sa.String(300)),
        sa.Column("note", sa.String(300)),
        sa.Column("claim_id", sa.Uuid()),
        sa.Column("held", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "after_left_ok", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("ended_there", sa.String(8)),
        sa.Column("said_paid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("paid_before", _FIGURE),
        sa.Column("paid_before_on", sa.Date()),
        sa.UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_expense_claims_received_sender",
        ),
        sa.UniqueConstraint(
            "tenant_id", "claim_id", name="uq_expense_claims_received_claim"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            [f"{_S}.expense_claims.tenant_id", f"{_S}.expense_claims.id"],
            name="fk_expense_claims_received_claim_id",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_expense_claims_received_claim_id",
        "expense_claims_received",
        ["tenant_id", "claim_id"],
        schema=_S,
    )
    _table(
        "expense_claim_answer_shares",
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("claim", sa.String(80), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("why", sa.String(300)),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("owed", _FIGURE),
        sa.Column("paid", _FIGURE),
        sa.Column("open_amount", _FIGURE),
        sa.Column("paid_on", sa.Date()),
        sa.Column("why_lower", sa.String(500)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        created=False,
    )
    for statement in stamping_trigger_ddl("expense_claim_answer_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    for table in (
        "expense_claim_answer_shares",
        "expense_claims_received",
        "expense_claim_receiving",
        "expense_claim_category_matches",
        "expense_claim_to_pay_shares",
        "expense_claim_sent",
        "expense_claim_money",
    ):
        op.drop_table(table, schema=_S)
