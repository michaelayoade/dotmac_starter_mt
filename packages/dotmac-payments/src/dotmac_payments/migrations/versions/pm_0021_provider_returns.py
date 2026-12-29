"""What a person records of money a provider gave back.

Revision ID: pm_0021_provider_returns
Revises: pm_0020_slip_says

Two tables under forced row security: a return (one time money left the
provider's hands for one payment) and the answers to a report. A report gets
the word it is of and the provider's own id, a payout what it paid back for
refunds that failed. Nothing is booked for what was closed before.

Also: pm_0008's trigger refused every change of a payout but the taking back,
so the reason why it is not in the books (pm_0017) could never be written.
"""

from __future__ import annotations

# Closed Payments-owned schema/table identifiers only.
import sqlalchemy as sa

from alembic import op

revision = "pm_0021_provider_returns"
down_revision = "pm_0020_slip_says"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLES = ("provider_returns", "provider_report_answers")
_MONEY = sa.Numeric(20, 6)
#: What may be written on a return after it is added.
_LATER = (
    "refund_id",
    "loss_ref",
    "taken_off_in",
    "brought_back_in",
    "told",
    "ended_at",
    "ended_as",
    "ended_by",
    "ended_why",
    "undone_at",
    "undone_by",
    "undone_why",
)
#: The report's word and id, only where its key names exactly one word. The
#: stored name of a word is at most 150 characters; one that came without the
#: provider's id ends in ":alone" and names none.
_FILL = """
    WITH found AS (
        SELECT r.id AS report, (array_agg(o.id))[1] AS outcome,
               (array_agg(o.outcome_reference))[1] AS said
        FROM mod_payments.provider_reports r
        JOIN mod_payments.payment_cash_outcomes o
          ON o.tenant_id = r.tenant_id AND o.provider_type = r.provider_type
         AND o.outcome_reference IN (
             left(substr(r.said_key, length(r.kind) + 2), 150)
                 || CASE WHEN r.kind = 'refund_failed' THEN '\\:failed' ELSE '' END,
             left(substr(r.said_key, length(r.kind) + 2), 146) || '\\:alone'
                 || CASE WHEN r.kind = 'refund_failed' THEN '\\:failed' ELSE '' END)
        WHERE r.tenant_id = :t
          AND r.kind IN ('refund', 'refund_failed', 'refund_to_check')
          AND left(r.said_key, length(r.kind) + 1) = r.kind || ':'
        GROUP BY r.id
        HAVING count(*) = 1
    )
    UPDATE mod_payments.provider_reports r
    SET outcome_id = f.outcome,
        provider_ref = CASE
            WHEN f.said LIKE '%\\:alone' OR f.said LIKE '%\\:alone\\:failed' THEN NULL
            ELSE 'refund:' || coalesce(r.connection_id::text || ':', '')
                 || regexp_replace(f.said, '\\:failed$', '')
        END
    FROM found f
    WHERE r.tenant_id = :t AND r.id = f.report
"""


def _payout_rule(also: str) -> str:
    """pm_0008's rule of the payout tables; ``also`` is what else may change."""
    return f"""
        CREATE OR REPLACE FUNCTION mod_payments.refuse_payout_mutation()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            -- marked as taken back, once, and nothing else{also}
            IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'provider_payouts' THEN
                IF OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NOT NULL
                   AND to_jsonb(NEW) - 'withdrawn_at' - 'withdrawn_by'
                       - 'withdrawn_why' = to_jsonb(OLD) - 'withdrawn_at'
                       - 'withdrawn_by' - 'withdrawn_why' THEN
                    RETURN NULL;
                END IF;{_WHY_NOT if also else ""}
            ELSIF TG_OP = 'UPDATE' THEN
                IF NOT OLD.withdrawn AND NEW.withdrawn
                   AND to_jsonb(NEW) - 'withdrawn' = to_jsonb(OLD) - 'withdrawn' THEN
                    RETURN NULL;
                END IF;
            END IF;
            RAISE EXCEPTION 'provider payouts are append-only'
                USING ERRCODE = 'restrict_violation';
        END $$
    """


_WHY_NOT = """
                IF to_jsonb(NEW) - 'not_booked_why'
                   = to_jsonb(OLD) - 'not_booked_why' THEN
                    RETURN NULL;
                END IF;"""


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column("tenant_id", sa.Uuid(), nullable=False)


def _own(table: str, column: str, target: str, name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=name,
    )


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
    op.add_column(
        "provider_payouts",
        sa.Column("brought_back", _MONEY, server_default="0", nullable=False),
        schema=_SCHEMA,
    )
    op.execute(_payout_rule(", or why it is not booked"))
    op.create_table(
        "provider_returns",
        _id(),
        _tenant(),
        sa.Column("confirmation_id", sa.Uuid()),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("connection_id", sa.Uuid()),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("how", sa.String(20), nullable=False),
        sa.Column("amount", _MONEY, nullable=False),
        sa.Column("loss", _MONEY, nullable=False),
        sa.Column("correction_id", sa.Uuid()),
        sa.Column("refund_id", sa.Uuid()),
        sa.Column("loss_ref", sa.Uuid()),
        sa.Column("taken_off_in", sa.Uuid()),
        sa.Column("brought_back_in", sa.Uuid()),
        sa.Column("told", sa.Text()),
        sa.Column("said_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("said_by", sa.String(160), nullable=False),
        sa.Column("why", sa.String(400), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("ended_as", sa.String(10)),
        sa.Column("ended_by", sa.String(160)),
        sa.Column("ended_why", sa.String(400)),
        sa.Column("undone_at", sa.DateTime(timezone=True)),
        sa.Column("undone_by", sa.String(160)),
        sa.Column("undone_why", sa.String(400)),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        _own(
            "provider_returns",
            "confirmation_id",
            "payment_confirmations",
            "fk_provider_returns_confirmation",
        ),
        _own(
            "provider_returns",
            "taken_off_in",
            "provider_payouts",
            "fk_provider_returns_taken_off",
        ),
        _own(
            "provider_returns",
            "brought_back_in",
            "provider_payouts",
            "fk_provider_returns_brought_back",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_provider_returns_tenant_id"),
        sa.CheckConstraint(
            "how IN ('gave_back', 'bank_took')", name="ck_provider_returns_how"
        ),
        sa.CheckConstraint(
            "amount >= 0 AND loss >= 0 AND amount + loss > 0",
            name="ck_provider_returns_money",
        ),
        sa.CheckConstraint(
            "confirmation_id IS NOT NULL OR amount = 0",
            name="ck_provider_returns_payment",
        ),
        sa.CheckConstraint(
            "amount > 0 OR correction_id IS NULL",
            name="ck_provider_returns_correction",
        ),
        sa.CheckConstraint(
            "(ended_at IS NULL) = (ended_as IS NULL) AND "
            "(ended_as IS NULL OR ended_as IN ('wrong', 'failed'))",
            name="ck_provider_returns_ended",
        ),
        sa.CheckConstraint(
            "brought_back_in IS NULL OR (ended_as IS NOT NULL AND "
            "ended_as = 'failed' AND taken_off_in IS NOT NULL "
            "AND brought_back_in <> taken_off_in)",
            name="ck_provider_returns_brought_back",
        ),
        sa.CheckConstraint(
            "undone_at IS NULL OR (ended_as IS NOT NULL AND ended_as = 'failed' "
            "AND taken_off_in IS NULL AND brought_back_in IS NULL "
            "AND undone_by IS NOT NULL AND undone_why IS NOT NULL)",
            name="ck_provider_returns_undone",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_provider_returns_payment",
        "provider_returns",
        ["tenant_id", "confirmation_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "provider_report_answers",
        _id(),
        _tenant(),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("answer", sa.String(30), nullable=False),
        sa.Column("return_id", sa.Uuid()),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_by", sa.String(160), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        _own(
            "provider_report_answers",
            "report_id",
            "provider_reports",
            "fk_report_answers_report",
        ),
        _own(
            "provider_report_answers",
            "return_id",
            "provider_returns",
            "fk_report_answers_return",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_provider_report_answers_tenant_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_report_answers_report",
        "provider_report_answers",
        ["tenant_id", "report_id", "answered_at"],
        schema=_SCHEMA,
    )
    for table in _TABLES:
        _kept_to_the_company(table)
    op.execute(
        f"GRANT UPDATE ({', '.join(_LATER)}) ON {_SCHEMA}.provider_returns "
        "TO app_user"
    )
    later = " ".join(f"- '{name}'" for name in _LATER)
    op.execute(f"""
        CREATE FUNCTION mod_payments.refuse_return_mutation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            -- linked to what booked or netted it, ended once, and a failure
            -- taken back once
            IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'provider_returns' THEN
                IF to_jsonb(NEW) {later} = to_jsonb(OLD) {later}
                   AND (OLD.ended_at IS NULL
                        OR (NEW.ended_at = OLD.ended_at
                            AND NEW.ended_as = OLD.ended_as
                            AND NEW.ended_by = OLD.ended_by
                            AND NEW.ended_why = OLD.ended_why))
                   AND (OLD.undone_at IS NULL
                        OR (NEW.undone_at = OLD.undone_at
                            AND NEW.undone_by = OLD.undone_by
                            AND NEW.undone_why = OLD.undone_why)) THEN
                    RETURN NULL;
                END IF;
            END IF;
            RAISE EXCEPTION 'provider returns and answers are append-only'
                USING ERRCODE = 'restrict_violation';
        END $$
    """)
    for table in _TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_immutable AFTER UPDATE OR DELETE "
            f"ON {_SCHEMA}.{table} FOR EACH ROW "
            "EXECUTE FUNCTION mod_payments.refuse_return_mutation()"
        )
    op.add_column(
        "provider_reports", sa.Column("outcome_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "provider_reports",
        sa.Column("provider_ref", sa.String(200)),
        schema=_SCHEMA,
    )
    bind = op.get_bind()
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    # Row security hides every row unless a company is named.
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        bind.execute(sa.text(_FILL), {"t": tenant})
    bind.execute(company, {"t": ""})


def downgrade() -> None:
    bind = op.get_bind()
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    held = sa.text(
        "SELECT EXISTS (SELECT 1 FROM mod_payments.provider_returns "
        "WHERE tenant_id = :t) OR EXISTS (SELECT 1 FROM "
        # an answer "nothing was taken" has no return and would be dropped
        "mod_payments.provider_report_answers WHERE tenant_id = :t) "
        "OR EXISTS (SELECT 1 FROM "
        "mod_payments.provider_payouts WHERE tenant_id = :t AND brought_back <> 0)"
    )
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        if bind.scalar(held, {"t": tenant}):
            raise RuntimeError(
                "money given back by a provider is recorded here; the way down "
                "would drop it"
            )
    bind.execute(company, {"t": ""})
    op.drop_column("provider_reports", "provider_ref", schema=_SCHEMA)
    op.drop_column("provider_reports", "outcome_id", schema=_SCHEMA)
    op.drop_table("provider_report_answers", schema=_SCHEMA)
    op.drop_table("provider_returns", schema=_SCHEMA)
    op.execute("DROP FUNCTION mod_payments.refuse_return_mutation()")
    op.execute(_payout_rule(""))
    op.drop_column("provider_payouts", "brought_back", schema=_SCHEMA)
