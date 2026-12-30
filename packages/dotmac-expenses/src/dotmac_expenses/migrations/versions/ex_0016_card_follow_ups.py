"""Who explained each card claim line, the same-amount note, which card line
repaid an advance, and refunds.

Revision ID: ex_0016_card_follow_ups
Revises: ex_0015_company_cards

Additive.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0016_card_follow_ups"
down_revision = "ex_0015_company_cards"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_COLUMNS = (
    ("expense_claim_lines", "explained_by_party_id", sa.Uuid()),
    ("expense_claim_lines", "same_amount_note", sa.String(500)),
    ("expense_advance_uses", "card_line_id", sa.Uuid()),
)


_REFUNDS = "expense_card_refunds"
_STATUSES = (
    "status IN ('to_explain', 'in_claim', 'private', 'matched', 'disputed', 'double'{})"
)


def _statuses(more: str) -> None:
    name = "ck_expense_card_lines_status"
    op.drop_constraint(name, "expense_card_lines", schema=_SCHEMA)
    op.create_check_constraint(
        name, "expense_card_lines", _STATUSES.format(more), schema=_SCHEMA
    )


def upgrade() -> None:
    # "not of this card", and a rate with the places the books keep
    _statuses(", 'removed'")
    op.alter_column(
        "expense_card_lines", "rate", type_=sa.Numeric(20, 10), schema=_SCHEMA
    )
    for table, name, held in _COLUMNS:
        op.add_column(table, sa.Column(name, held), schema=_SCHEMA)
    op.create_table(
        _REFUNDS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("back_line_id", sa.Uuid(), nullable=False),
        sa.Column("bought_line_id", sa.Uuid(), nullable=False),
        sa.Column("claim_line_id", sa.Uuid()),
        sa.Column("booked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("refunded_on", sa.Date(), nullable=False),
        sa.Column("undone_on", sa.Date()),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_REFUNDS}_tenant_id"),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_REFUNDS} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_REFUNDS} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_REFUNDS}_tenant_isolation ON {_SCHEMA}.{_REFUNDS} "
        "USING (tenant_id = current_setting('app.current_tenant', true)::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);"
    )
    # Nothing here is ever deleted.
    for role in ("app_user", "app_admin"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{_REFUNDS} TO {role};")


def downgrade() -> None:
    _statuses("")
    op.alter_column(
        "expense_card_lines", "rate", type_=sa.Numeric(18, 6), schema=_SCHEMA
    )
    op.drop_table(_REFUNDS, schema=_SCHEMA)
    for table, name, _held in reversed(_COLUMNS):
        op.drop_column(table, name, schema=_SCHEMA)
