"""Company cards, their holders and statement lines; card claims and private
spending.

Revision ID: ex_0015_company_cards
Revises: ex_0014_category_tax

Additive. Every kept claim was paid by its person and every kept advance is an
advance: an installation without cards changes nothing.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0015_company_cards"
down_revision = "ex_0014_category_tax"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_MONEY = sa.Numeric(20, 6)
_TABLES = ("expense_cards", "expense_card_holdings", "expense_card_lines")


def _identity() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
    ]


def _keys(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id"),
    ]


def _to_card(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "card_id"],
        [f"{_SCHEMA}.expense_cards.tenant_id", f"{_SCHEMA}.expense_cards.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_card_id",
    )


def _paid_by(table: str) -> None:
    op.add_column(
        table,
        sa.Column("paid_by", sa.String(16), nullable=False, server_default="person"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        f"ck_{table}_paid_by",
        table,
        "paid_by IN ('person', 'company_card')",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    op.create_table(
        "expense_cards",
        *_identity(),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("card_kind", sa.String(16), nullable=False),
        sa.Column("issuer", sa.String(160), nullable=False),
        sa.Column("last_four", sa.String(4), nullable=False),
        sa.Column("expiry_month", sa.String(7)),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("line_limit", _MONEY),
        sa.Column("monthly_limit", _MONEY),
        sa.Column("account_id", sa.Uuid()),
        sa.Column("bank_account_id", sa.Uuid()),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date()),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        *_keys("expense_cards"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_expense_cards_tenant_name"),
        sa.CheckConstraint(
            "last_four ~ '^[0-9]{4}$'", name="ck_expense_cards_last_four"
        ),
        sa.CheckConstraint(
            "card_kind IN ('pay_later', 'debit', 'prepaid')",
            name="ck_expense_cards_kind",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'blocked', 'ended')", name="ck_expense_cards_status"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "expense_card_holdings",
        *_identity(),
        sa.Column("card_id", sa.Uuid(), nullable=False),
        sa.Column("person_party_id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("to_day", sa.Date()),
        *_keys("expense_card_holdings"),
        _to_card("expense_card_holdings"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "person_party_id"],
            ["public.parties.tenant_id", "public.parties.id"],
            ondelete="RESTRICT",
            name="fk_expense_card_holdings_person",
        ),
        sa.CheckConstraint(
            "to_day IS NULL OR to_day >= from_day", name="ck_expense_card_holdings_days"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "expense_card_lines",
        *_identity(),
        sa.Column("card_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("direction", sa.String(3), nullable=False),
        sa.Column("amount", _MONEY, nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(18, 6)),
        sa.Column("booked_amount", _MONEY, nullable=False),
        sa.Column("booked_currency", sa.String(3), nullable=False),
        sa.Column("booked_day", sa.Date()),
        sa.Column("waiting_account_id", sa.Uuid()),
        sa.Column("words", sa.String(500), nullable=False, server_default=""),
        sa.Column("merchant", sa.String(200), nullable=False, server_default=""),
        sa.Column("reference", sa.String(200), nullable=False, server_default=""),
        sa.Column("note", sa.String(500), nullable=False, server_default=""),
        sa.Column("source", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="to_explain"),
        sa.Column("holder_party_id", sa.Uuid()),
        sa.Column("claim_line_id", sa.Uuid()),
        sa.Column("advance_id", sa.Uuid()),
        sa.Column("matched_line_id", sa.Uuid()),
        sa.Column("cleared_on", sa.Date()),
        *_keys("expense_card_lines"),
        sa.UniqueConstraint("tenant_id", "source", name="uq_expense_card_lines_source"),
        _to_card("expense_card_lines"),
        sa.CheckConstraint("amount > 0", name="ck_expense_card_lines_amount"),
        sa.CheckConstraint(
            "direction IN ('out', 'in')", name="ck_expense_card_lines_way"
        ),
        sa.CheckConstraint(
            "status IN ('to_explain', 'in_claim', 'private', 'matched', 'disputed', "
            "'double')",
            name="ck_expense_card_lines_status",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_expense_card_lines_status",
        "expense_card_lines",
        ["tenant_id", "status", "day"],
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

    _paid_by("expense_claims")
    _paid_by("claim_liabilities")
    op.add_column(
        "expense_claims",
        sa.Column("explained_by_party_id", sa.Uuid()),
        schema=_SCHEMA,
    )
    op.add_column(
        "expense_claim_lines", sa.Column("card_line_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "expense_claim_lines",
        sa.Column("no_proof_reason", sa.String(500)),
        schema=_SCHEMA,
    )
    op.add_column(
        "expense_cash_advances",
        sa.Column("kind", sa.String(24), nullable=False, server_default="advance"),
        schema=_SCHEMA,
    )
    for name, held in (
        ("card_line_id", sa.Uuid()),
        ("said_by_party_id", sa.Uuid()),
        ("taken_back_on", sa.Date()),
    ):
        op.add_column("expense_cash_advances", sa.Column(name, held), schema=_SCHEMA)
    # A private debt comes from a card line and stands only when its person said
    # so or two others approved it.
    op.create_check_constraint(
        "ck_expense_cash_advances_private",
        "expense_cash_advances",
        "kind = 'advance' OR (kind = 'private_card' AND card_line_id IS NOT NULL "
        "AND (status NOT IN ('paid_out', 'settled') OR approval_run_id IS NOT NULL "
        "OR said_by_party_id IS NOT DISTINCT FROM person_party_id))",
        schema=_SCHEMA,
    )
    op.execute(
        """
        CREATE FUNCTION mod_expenses.guard_claim_liability_paid_by()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF NEW.paid_by <> OLD.paid_by THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation',
              MESSAGE='who paid a claim is fixed at acceptance';
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION mod_expenses.guard_claim_liability_paid_by() "
        "FROM PUBLIC;"
    )
    op.execute(
        "CREATE TRIGGER claim_liabilities_paid_by_is_fixed "
        "BEFORE UPDATE ON mod_expenses.claim_liabilities FOR EACH ROW "
        "EXECUTE FUNCTION mod_expenses.guard_claim_liability_paid_by();"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION mod_expenses.guard_claim_liability_paid_by() CASCADE;")
    op.drop_constraint(
        "ck_expense_cash_advances_private", "expense_cash_advances", schema=_SCHEMA
    )
    for column in ("taken_back_on", "said_by_party_id", "card_line_id", "kind"):
        op.drop_column("expense_cash_advances", column, schema=_SCHEMA)
    for column in ("no_proof_reason", "card_line_id"):
        op.drop_column("expense_claim_lines", column, schema=_SCHEMA)
    op.drop_column("expense_claims", "explained_by_party_id", schema=_SCHEMA)
    for table in ("claim_liabilities", "expense_claims"):
        op.drop_constraint(f"ck_{table}_paid_by", table, schema=_SCHEMA)
        op.drop_column(table, "paid_by", schema=_SCHEMA)
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
