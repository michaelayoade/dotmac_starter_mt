"""One merchant account per provider (D-2061).

Revision ID: pm_0022_one_merchant_account
Revises: pm_0021_provider_returns

Tables under forced row security: whether a connection is the provider's
merchant account, and every answer to that. A third table keeps the
provider's own id of a confirmation's payment, one per provider. It only adds; what is there already belongs to the one
account.
"""

from __future__ import annotations

# Closed Payments-owned schema/table identifiers only.
import sqlalchemy as sa

from alembic import op

revision = "pm_0022_one_merchant_account"
down_revision = "pm_0021_provider_returns"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLES = ("provider_accounts", "provider_account_answers", "provider_payment_ids")
#: What may be written on a question after it is added.
_LATER = ("answer", "answered_at", "answered_by")


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column("tenant_id", sa.Uuid(), nullable=False)


def _kept_to_the_company(table: str) -> None:
    op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{table} TO app_user")


def upgrade() -> None:
    op.create_table(
        "provider_accounts",
        _id(),
        _tenant(),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("connection_name", sa.String(200), nullable=False),
        sa.Column("account_mark", sa.String(64), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answer", sa.String(10)),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
        sa.Column("answered_by", sa.String(160)),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_provider_accounts_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "provider_type",
            "connection_id",
            "account_mark",
            name="uq_provider_accounts_connection",
        ),
        sa.CheckConstraint(
            "answer IS NULL OR answer IN ('same', 'another')",
            name="ck_provider_accounts_answer",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "provider_account_answers",
        _id(),
        _tenant(),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("answer", sa.String(10), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_by", sa.String(160), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{_SCHEMA}.provider_accounts.tenant_id",
                f"{_SCHEMA}.provider_accounts.id",
            ],
            ondelete="RESTRICT",
            name="fk_account_answers_account",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_provider_account_answers_tenant_id"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "provider_payment_ids",
        _id(),
        _tenant(),
        sa.Column("confirmation_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("provider_payment_id", sa.String(160), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "confirmation_id"],
            [
                f"{_SCHEMA}.payment_confirmations.tenant_id",
                f"{_SCHEMA}.payment_confirmations.id",
            ],
            ondelete="CASCADE",
            name="fk_provider_payment_ids_confirmation",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_provider_payment_ids_tenant_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "confirmation_id", name="uq_provider_payment_ids_confirmation"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "provider_type",
            "provider_payment_id",
            name="uq_provider_payment_ids_payment",
        ),
        schema=_SCHEMA,
    )
    for table in _TABLES:
        _kept_to_the_company(table)
    op.execute(
        f"GRANT UPDATE ({', '.join(_LATER)}) ON {_SCHEMA}.provider_accounts TO app_user"
    )
    later = " ".join(f"- '{name}'" for name in _LATER)
    op.execute(f"""
        CREATE FUNCTION mod_payments.refuse_account_mutation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            -- the standing answer of a question changes, nothing else
            IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'provider_accounts' THEN
                IF to_jsonb(NEW) {later} = to_jsonb(OLD) {later}
                   AND NEW.answer IS NOT NULL THEN
                    RETURN NULL;
                END IF;
            END IF;
            RAISE EXCEPTION 'merchant account questions and answers are kept'
                USING ERRCODE = 'restrict_violation';
        END $$
    """)
    for table in _TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_immutable AFTER UPDATE OR DELETE "
            f"ON {_SCHEMA}.{table} FOR EACH ROW "
            "EXECUTE FUNCTION mod_payments.refuse_account_mutation()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    # an answer of a person, or a second question, would be lost
    held = sa.text(
        "SELECT EXISTS (SELECT 1 FROM mod_payments.provider_account_answers "
        "WHERE tenant_id = :t AND answered_by <> 'system') OR EXISTS (SELECT 1 "
        "FROM mod_payments.provider_accounts WHERE tenant_id = :t "
        "AND answer IS NULL) OR EXISTS (SELECT 1 FROM "
        "mod_payments.provider_payment_ids WHERE tenant_id = :t)"
    )
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        if bind.scalar(held, {"t": tenant}):
            raise RuntimeError(
                "what was said of a provider's merchant account or payment is "
                "recorded here; the way down would drop it"
            )
    bind.execute(company, {"t": ""})
    op.drop_table("provider_payment_ids", schema=_SCHEMA)
    op.drop_table("provider_account_answers", schema=_SCHEMA)
    op.drop_table("provider_accounts", schema=_SCHEMA)
    op.execute("DROP FUNCTION mod_payments.refuse_account_mutation()")
