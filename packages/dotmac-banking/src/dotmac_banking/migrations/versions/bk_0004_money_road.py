"""Matches that can be undone, withdrawn money, and transfers between accounts.

Revision ID: bk_0004_money_road
Revises: bk_0003_payees
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bk_0004_money_road"
down_revision = "bk_0003_payees"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_banking"
_MONEY = sa.Numeric(20, 6)


def _moment(name: str) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    # A ledger account is named only where an accounting module is used.
    op.alter_column(
        "bank_accounts",
        "cash_account_ref",
        existing_type=sa.String(240),
        nullable=True,
        schema=_SCHEMA,
    )
    # The same number may be held in two currencies.
    op.drop_constraint(
        "uq_bank_accounts_identifier", "bank_accounts", schema=_SCHEMA, type_="unique"
    )
    op.create_unique_constraint(
        "uq_bank_accounts_identifier",
        "bank_accounts",
        ["tenant_id", "institution_id", "account_identifier", "currency_code"],
        schema=_SCHEMA,
    )

    op.add_column(
        "cash_account_observations",
        sa.Column("status", sa.String(20), server_default="standing", nullable=False),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_cash_observations_status",
        "cash_account_observations",
        "status IN ('standing','withdrawn')",
        schema=_SCHEMA,
    )

    for column in (
        sa.Column("content_ref", sa.String(80), server_default="", nullable=False),
        sa.Column("reversed_by_id", sa.Uuid()),
        sa.Column("reversed_at", sa.DateTime(timezone=True)),
        sa.Column("reversal_reason", sa.String(500)),
    ):
        op.add_column("match_decisions", column, schema=_SCHEMA)
    op.drop_constraint(
        "uq_match_decisions_line", "match_decisions", schema=_SCHEMA, type_="unique"
    )
    op.create_index(
        "uq_match_decisions_live_line",
        "match_decisions",
        ["tenant_id", "statement_line_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'accepted'"),
    )

    op.create_table(
        "bank_transfers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("from_account_id", sa.Uuid(), nullable=False),
        sa.Column("to_account_id", sa.Uuid(), nullable=False),
        sa.Column("on", sa.Date(), nullable=False),
        sa.Column("amount", _MONEY, nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(20, 10)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("recorded_by_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reversed_on", sa.Date()),
        _moment("created_at"),
        _moment("updated_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_bank_transfers_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_bank_transfers_tenant",
            ondelete="CASCADE",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["tenant_id", column],
                [f"{_SCHEMA}.bank_accounts.tenant_id", f"{_SCHEMA}.bank_accounts.id"],
                name=f"fk_bank_transfers_{column}",
                ondelete="RESTRICT",
            )
            for column in ("from_account_id", "to_account_id")
        ),
        sa.CheckConstraint("amount > 0", name="ck_bank_transfers_amount"),
        sa.CheckConstraint(
            "from_account_id <> to_account_id", name="ck_bank_transfers_accounts"
        ),
        sa.CheckConstraint("rate IS NULL OR rate > 0", name="ck_bank_transfers_rate"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_bank_transfers_live_ref",
        "bank_transfers",
        ["tenant_id", "reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'recorded'"),
    )
    op.execute("ALTER TABLE mod_banking.bank_transfers ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_banking.bank_transfers FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bank_transfers_tenant_isolation ON mod_banking.bank_transfers "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_banking.bank_transfers TO app_user"
    )


def downgrade() -> None:
    op.drop_table("bank_transfers", schema=_SCHEMA)
    op.drop_index("uq_match_decisions_live_line", "match_decisions", schema=_SCHEMA)
    # Fails where a match was undone and made again: nothing is deleted here.
    op.create_unique_constraint(
        "uq_match_decisions_line",
        "match_decisions",
        ["tenant_id", "statement_line_id"],
        schema=_SCHEMA,
    )
    for column in ("content_ref", "reversed_by_id", "reversed_at", "reversal_reason"):
        op.drop_column("match_decisions", column, schema=_SCHEMA)
    op.drop_constraint(
        "ck_cash_observations_status",
        "cash_account_observations",
        schema=_SCHEMA,
        type_="check",
    )
    op.drop_column("cash_account_observations", "status", schema=_SCHEMA)
