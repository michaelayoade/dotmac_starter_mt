"""Category accounts, cash advances, their uses and where a document is paid.

Revision ID: ex_0005_advances_and_payees
Revises: ex_0004_request_approval_run

Additive: one nullable column and three tenant tables.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0005_advances_and_payees"
down_revision = "ex_0004_request_approval_run"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_MONEY = sa.Numeric(20, 6)
_TABLES = (
    "expense_cash_advances",
    "expense_advance_uses",
    "expense_payee_accounts",
)


def _identity() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
    ]


def _times() -> list[sa.Column]:
    return [
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        )
        for name in ("created_at", "updated_at")
    ]


def _keys(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id"),
    ]


def upgrade() -> None:
    op.add_column(
        "expense_categories",
        sa.Column("expense_account_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "expense_claim_lines",
        sa.Column("lowered_reason", sa.String(500)),
        schema=_SCHEMA,
    )
    op.add_column(
        "expense_claim_lines",
        sa.Column("tax_amount", sa.Numeric(18, 2), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    op.create_table(
        "expense_cash_advances",
        *_identity(),
        sa.Column("reference", sa.String(80), nullable=False),
        sa.Column("person_party_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(500), nullable=False),
        sa.Column("requested_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("amount", _MONEY, nullable=False),
        sa.Column("approved_amount", _MONEY),
        sa.Column("lowered_reason", sa.String(500)),
        sa.Column("approved_by_id", sa.Uuid()),
        sa.Column("approval_run_id", sa.Uuid()),
        sa.Column("decision_reason", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("paid_on", sa.Date()),
        sa.Column("paid_reference", sa.String(160)),
        sa.Column("paid_from_account_id", sa.Uuid()),
        sa.Column("payment_id", sa.Uuid()),
        *_times(),
        *_keys("expense_cash_advances"),
        sa.UniqueConstraint(
            "tenant_id", "reference", name="uq_expense_cash_advances_reference"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "person_party_id"],
            ["public.parties.tenant_id", "public.parties.id"],
            ondelete="RESTRICT",
            name="fk_expense_cash_advances_person",
        ),
        sa.CheckConstraint("amount > 0", name="ck_expense_cash_advances_amount"),
        sa.CheckConstraint(
            "approved_amount IS NULL OR "
            "(approved_amount > 0 AND approved_amount <= amount)",
            name="ck_expense_cash_advances_approved",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'submitted', 'approved', 'rejected', 'paid_out', "
            "'settled', 'cancelled')",
            name="ck_expense_cash_advances_status",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "expense_advance_uses",
        *_identity(),
        sa.Column("advance_id", sa.Uuid(), nullable=False),
        sa.Column("liability_id", sa.Uuid()),
        sa.Column("settlement_id", sa.Uuid()),
        sa.Column("amount", _MONEY, nullable=False),
        sa.Column("used_on", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("recorded_by", sa.String(255), nullable=False),
        sa.Column("undone_on", sa.Date()),
        sa.Column("undone_reason", sa.Text()),
        *_keys("expense_advance_uses"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "advance_id"],
            [
                f"{_SCHEMA}.expense_cash_advances.tenant_id",
                f"{_SCHEMA}.expense_cash_advances.id",
            ],
            ondelete="RESTRICT",
            name="fk_expense_advance_uses_advance",
        ),
        sa.CheckConstraint("amount > 0", name="ck_expense_advance_uses_amount"),
        sa.CheckConstraint(
            "(liability_id IS NULL) = (settlement_id IS NULL)",
            name="ck_expense_advance_uses_target",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_expense_advance_uses_live_claim",
        "expense_advance_uses",
        ["tenant_id", "advance_id", "liability_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("undone_on IS NULL AND liability_id IS NOT NULL"),
    )
    op.create_table(
        "expense_payee_accounts",
        *_identity(),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("bank_code", sa.String(40), nullable=False),
        sa.Column("account_name", sa.String(160), nullable=False),
        sa.Column("account_secret_sealed", sa.Text()),
        *_times(),
        *_keys("expense_payee_accounts"),
        sa.UniqueConstraint(
            "tenant_id", "document_id", name="uq_expense_payee_accounts_document"
        ),
        schema=_SCHEMA,
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table} "
            "USING (tenant_id = current_setting('app.current_tenant', true)::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);"
        )
        # Nothing here is ever deleted.
        for role in ("app_user", "app_admin"):
            op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{table} TO {role};")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    op.drop_column("expense_claim_lines", "lowered_reason", schema=_SCHEMA)
    op.drop_column("expense_claim_lines", "tax_amount", schema=_SCHEMA)
    op.drop_column("expense_categories", "expense_account_id", schema=_SCHEMA)
