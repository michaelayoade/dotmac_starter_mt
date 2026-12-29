"""The account number sealed, reconciliation chains, doubtful lines, booking
rules; and money seen elsewhere may be withdrawn.

``bk_0001`` let nobody change an observation, so ``bk_0004``'s withdrawal could
not be saved: its status alone may now go from standing to withdrawn.

Sealing the numbers needs the app key; without it the step does nothing.

Revision ID: bk_0005_numbers_and_left_overs
Revises: bk_0004_money_road
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.record_secrets import seal_column, unseal_column

from alembic import op

revision = "bk_0005_numbers_and_left_overs"
down_revision = "bk_0004_money_road"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "app_key_guard.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_banking"
_ACCOUNTS = f"{_SCHEMA}.bank_accounts"
_NUMBER = "number_secret_sealed"

_OBSERVATION_GUARD = """
CREATE FUNCTION mod_banking.protect_cash_observation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.status = 'standing' AND NEW.status = 'withdrawn'
     AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'banking evidence is append-only';
END; $$;
"""


def _each_company(statement: str) -> None:
    """Row security hides every row from the step unless a company is set."""
    connection = op.get_bind()
    setting = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    for (tenant,) in connection.execute(sa.text("SELECT id FROM public.tenants")).all():
        connection.execute(setting, {"t": str(tenant)})
        connection.execute(sa.text(statement), {"t": tenant})
    connection.execute(setting, {"t": ""})


def _observation_trigger(function: str) -> None:
    op.execute(
        "DROP TRIGGER protect_banking_evidence ON mod_banking.cash_account_observations"
    )
    op.execute(
        "CREATE TRIGGER protect_banking_evidence BEFORE UPDATE OR DELETE ON "
        "mod_banking.cash_account_observations FOR EACH ROW "
        f"EXECUTE FUNCTION mod_banking.{function}()"
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.add_column(
        "bank_accounts", sa.Column("number_end", sa.String(4)), schema=_SCHEMA
    )
    op.add_column(
        "bank_accounts",
        sa.Column("number_changed_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.drop_constraint(
        "uq_bank_accounts_identifier", "bank_accounts", schema=_SCHEMA, type_="unique"
    )
    _each_company(
        "UPDATE mod_banking.bank_accounts SET "
        "number_end = right(account_identifier, 4) WHERE tenant_id = :t"
    )
    seal_column(op.get_bind(), _ACCOUNTS, "account_identifier", _NUMBER)
    op.alter_column("bank_accounts", _NUMBER, nullable=True, schema=_SCHEMA)

    op.add_column(
        "bank_statement_lines",
        sa.Column("check_state", sa.String(20), server_default="", nullable=False),
        schema=_SCHEMA,
    )

    for column in (
        sa.Column("previous_id", sa.Uuid()),
        sa.Column("left_over", sa.JSON()),
        sa.Column("refused_reason", sa.String(500)),
        sa.Column("account_id", sa.Uuid()),
        sa.Column("as_of", sa.Date()),
        sa.Column("chain_start", sa.Date()),
    ):
        op.add_column("reconciliations", column, schema=_SCHEMA)
    _each_company(
        "UPDATE mod_banking.reconciliations r SET account_id = s.account_id, "
        "as_of = s.period_end, chain_start = s.period_start "
        "FROM mod_banking.bank_statements s WHERE r.tenant_id = :t "
        "AND s.tenant_id = r.tenant_id AND s.id = r.statement_id"
    )
    op.create_foreign_key(
        "fk_reconciliations_account",
        "reconciliations",
        "bank_accounts",
        ["tenant_id", "account_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        "uq_reconciliations_statement",
        "reconciliations",
        schema=_SCHEMA,
        type_="unique",
    )
    op.create_index(
        "uq_reconciliations_statement",
        "reconciliations",
        ["tenant_id", "statement_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status <> 'rejected'"),
    )

    op.execute(_OBSERVATION_GUARD)
    _observation_trigger("protect_cash_observation")
    op.execute(
        "GRANT UPDATE (status) ON mod_banking.cash_account_observations TO app_user"
    )

    op.create_table(
        "booking_rules",
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("words", sa.Text(), nullable=False),
        sa.Column(
            "direction",
            sa.Enum("credit", "debit", name="linedirection", native_enum=False),
        ),
        sa.Column("ledger_account_ref", sa.String(240), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.CheckConstraint(
            "direction IN ('credit', 'debit')", name="ck_booking_rules_direction"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_booking_rules_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_booking_rules_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_booking_rules_name"),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_banking.booking_rules ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_banking.booking_rules FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY booking_rules_tenant_isolation ON mod_banking.booking_rules "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_banking.booking_rules TO app_user"
    )


def downgrade() -> None:
    op.drop_table("booking_rules", schema=_SCHEMA)
    op.execute(
        "REVOKE UPDATE (status) ON mod_banking.cash_account_observations FROM app_user"
    )
    _observation_trigger("protect_banking_evidence")
    op.execute("DROP FUNCTION mod_banking.protect_cash_observation()")
    op.drop_index("uq_reconciliations_statement", "reconciliations", schema=_SCHEMA)
    # Fails where one was refused and made again: nothing is deleted here.
    op.create_unique_constraint(
        "uq_reconciliations_statement",
        "reconciliations",
        ["tenant_id", "statement_id"],
        schema=_SCHEMA,
    )
    op.drop_constraint(
        "fk_reconciliations_account",
        "reconciliations",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    for column in (
        "previous_id",
        "left_over",
        "refused_reason",
        "account_id",
        "as_of",
        "chain_start",
    ):
        op.drop_column("reconciliations", column, schema=_SCHEMA)
    op.drop_column("bank_statement_lines", "check_state", schema=_SCHEMA)
    unseal_column(op.get_bind(), _ACCOUNTS, _NUMBER, "account_identifier")
    op.create_unique_constraint(
        "uq_bank_accounts_identifier",
        "bank_accounts",
        ["tenant_id", "institution_id", "account_identifier", "currency_code"],
        schema=_SCHEMA,
    )
    op.drop_column("bank_accounts", "number_end", schema=_SCHEMA)
    op.drop_column("bank_accounts", "number_changed_at", schema=_SCHEMA)
