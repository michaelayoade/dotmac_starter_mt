"""The ledger's definitions, and what the database holds for posted entries.

Revision ID: ac_0007_ledger_definitions
Revises: ac_0006_tenant_settings
Create Date: 2026-12-26

No amount, date or posted row changes. A journal's lines are no longer removed with it by the
database (a recorded row is never removed unseen); accounts get "counts as cash"
(off); a journal gets who made and who approved it, and the statuses SUBMITTED
and APPROVED. The database no longer demands that voiding a draft has two
persons: that is a setting, off by default (D-308).

Guards added: posting only into an open or reopened month that holds the posting
date; a reversal is never dated before its original; a posted line is exactly its
journal line.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0007_ledger_definitions"
down_revision = "ac_0006_tenant_settings"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"

# ac_0003's function with the two unbooked statuses, the month and the date.
_JOURNAL_GUARD = """
CREATE OR REPLACE FUNCTION mod_accounting.protect_posted_journal()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE journal_line_count bigint;
DECLARE ledger_line_count bigint;
DECLARE ledger_debit numeric;
DECLARE ledger_credit numeric;
DECLARE ledger_original_debit numeric;
DECLARE ledger_original_credit numeric;
BEGIN
  IF TG_OP='INSERT' THEN
    IF NEW.status<>'DRAFT' THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a journal must be assembled as draft';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP='DELETE' THEN
    IF OLD.status<>'DRAFT' THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posted journals cannot be deleted';
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status IN ('DRAFT','APPROVED') AND NEW.status='POSTED' THEN
    SELECT count(*) INTO journal_line_count
    FROM mod_accounting.journal_lines line
    WHERE line.tenant_id=NEW.tenant_id AND line.journal_id=NEW.id;
    SELECT count(*), COALESCE(sum(debit),0), COALESCE(sum(credit),0),
           COALESCE(sum(original_debit),0), COALESCE(sum(original_credit),0)
    INTO ledger_line_count, ledger_debit, ledger_credit,
         ledger_original_debit, ledger_original_credit
    FROM mod_accounting.posted_ledger_lines ledger
    WHERE ledger.tenant_id=NEW.tenant_id AND ledger.journal_id=NEW.id;
    IF journal_line_count<2 OR ledger_line_count<>journal_line_count
       OR ledger_debit<=0 OR ledger_debit<>ledger_credit
       OR ledger_debit<>NEW.total_debit_functional
       OR ledger_credit<>NEW.total_credit_functional
       OR ledger_original_debit<=0
       OR ledger_original_debit<>ledger_original_credit
       OR ledger_original_debit<>NEW.total_debit
       OR ledger_original_credit<>NEW.total_credit
       OR NEW.approval_reference IS NULL OR NEW.posted_by IS NULL OR NEW.posted_at IS NULL THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posted journal requires complete balanced ledger evidence';
    END IF;
    PERFORM 1 FROM mod_accounting.fiscal_periods period
    WHERE period.tenant_id=NEW.tenant_id AND period.id=NEW.fiscal_period_id
      AND period.status IN ('OPEN','REOPENED')
      AND NEW.posting_date BETWEEN period.start_date AND period.end_date
    FOR SHARE;
    IF NOT FOUND THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting needs an open month that holds the posting date';
    END IF;
    IF NEW.reverses_journal_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM mod_accounting.journal_entries original
      WHERE original.tenant_id=NEW.tenant_id AND original.id=NEW.reverses_journal_id
        AND original.posting_date>NEW.posting_date
    ) THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a reversal is never dated before its original';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status='DRAFT' AND NEW.status='VOID' THEN
    IF OLD.posted_at IS NOT NULL OR OLD.posted_by IS NOT NULL
       OR OLD.approval_reference IS NOT NULL OR OLD.reversal_journal_id IS NOT NULL
       OR EXISTS (
         SELECT 1 FROM mod_accounting.posted_ledger_lines ledger
         WHERE ledger.tenant_id=OLD.tenant_id AND ledger.journal_id=OLD.id
       )
       OR NOT EXISTS (
         SELECT 1 FROM mod_accounting.period_events event
         WHERE event.tenant_id=OLD.tenant_id
           AND event.period_id=OLD.fiscal_period_id
           AND event.event_kind='JOURNAL_VOID'
           AND event.from_status='DRAFT' AND event.to_status='VOID'
           AND event.evidence->>'journal_id'=OLD.id::text
           AND length(btrim(event.evidence->>'reason'))>0
           AND length(btrim(event.actor_ref))>0
           AND length(btrim(event.approval_reference))>0
           AND length(btrim(event.evidence->>'approved_by'))>0
       )
       OR (to_jsonb(NEW)-ARRAY['status','updated_at']) <> (to_jsonb(OLD)-ARRAY['status','updated_at']) THEN
      RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='void requires a never-posted draft and a recorded void event';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status='DRAFT' AND NEW.status='DRAFT' THEN
    RETURN NEW;
  END IF;
  IF (OLD.status, NEW.status) IN (
       ('DRAFT','SUBMITTED'), ('SUBMITTED','APPROVED'),
       ('SUBMITTED','DRAFT'), ('APPROVED','DRAFT'))
     AND (to_jsonb(NEW)-ARRAY['status','approved_by','approved_at','updated_at'])
       = (to_jsonb(OLD)-ARRAY['status','approved_by','approved_at','updated_at']) THEN
    RETURN NEW;
  END IF;
  IF OLD.status='POSTED' AND NEW.status='REVERSED'
     AND OLD.reversal_journal_id IS NULL AND NEW.reversal_journal_id IS NOT NULL
     AND EXISTS (
       SELECT 1 FROM mod_accounting.journal_entries reversal
       WHERE reversal.tenant_id=OLD.tenant_id
         AND reversal.id=NEW.reversal_journal_id
         AND reversal.reverses_journal_id=OLD.id
         AND reversal.status='POSTED'
     )
     AND (to_jsonb(NEW)-ARRAY['status','reversal_journal_id','updated_at']) = (to_jsonb(OLD)-ARRAY['status','reversal_journal_id','updated_at']) THEN
    RETURN NEW;
  END IF;
  IF OLD.status IN ('SUBMITTED','APPROVED') THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a sent-in journal is changed only after it is sent back';
  END IF;
  IF OLD.status='DRAFT' THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid draft journal transition';
  END IF;
  RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posted journal content is immutable';
END; $$;
"""

_LEDGER_LINE_GUARD = """
CREATE FUNCTION mod_accounting.require_ledger_line_is_journal_line()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM mod_accounting.journal_lines line
    JOIN mod_accounting.journal_entries journal
      ON journal.tenant_id=line.tenant_id AND journal.id=line.journal_id
    WHERE line.tenant_id=NEW.tenant_id AND line.id=NEW.journal_line_id
      AND line.journal_id=NEW.journal_id AND line.account_id=NEW.account_id
      AND line.debit_functional=NEW.debit AND line.credit_functional=NEW.credit
      AND line.debit=NEW.original_debit AND line.credit=NEW.original_credit
      AND journal.fiscal_period_id=NEW.fiscal_period_id
      AND journal.posting_date=NEW.posting_date
      AND journal.currency_code=NEW.currency_code
  ) THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a posted line must be exactly its journal line';
  END IF;
  RETURN NEW;
END; $$;
"""


def _status_check(values: str) -> None:
    op.execute(
        "ALTER TABLE mod_accounting.journal_entries "
        "DROP CONSTRAINT ck_journal_entries_status"
    )
    op.execute(
        "ALTER TABLE mod_accounting.journal_entries "
        f"ADD CONSTRAINT ck_journal_entries_status CHECK (status IN ({values}))"
    )


def _journal_key(name: str, ondelete: str) -> None:
    op.create_foreign_key(
        name,
        "journal_lines",
        "journal_entries",
        ["tenant_id", "journal_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete=ondelete,
    )


def _refused_bookings() -> None:
    op.create_table(
        "refused_bookings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("document_kind", sa.String(80), nullable=False),
        sa.Column("document_id", sa.String(255), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor_ref", sa.String(255), nullable=False),
        sa.Column("refused_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("month_closed", sa.Boolean(), server_default="false", nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_refused_bookings_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_refused_bookings_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            name="uq_refused_bookings_document",
        ),
        schema=_SCHEMA,
    )
    for statement in (
        "ALTER TABLE mod_accounting.refused_bookings ENABLE ROW LEVEL SECURITY;",
        "ALTER TABLE mod_accounting.refused_bookings FORCE ROW LEVEL SECURITY;",
        "CREATE POLICY refused_bookings_tenant_isolation ON "
        "mod_accounting.refused_bookings USING "
        "(tenant_id=public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id=public.app_current_tenant_id());",
        "GRANT SELECT, INSERT, UPDATE ON mod_accounting.refused_bookings TO app_user;",
    ):
        op.execute(statement)


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))

    op.drop_constraint(
        "fk_journal_lines_tenant_journal",
        "journal_lines",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    _journal_key("fk_journal_lines_tenant_journal", "RESTRICT")

    op.add_column(
        "accounts",
        sa.Column("is_cash", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    for name, type_ in (
        ("made_by", sa.String(255)),
        ("approved_by", sa.String(255)),
        ("approved_at", sa.DateTime(timezone=True)),
    ):
        op.add_column(
            "journal_entries",
            sa.Column(name, type_, nullable=True),
            schema=_SCHEMA,
        )
    _status_check("'DRAFT','SUBMITTED','APPROVED','POSTED','REVERSED','VOID'")

    _refused_bookings()
    op.execute(_JOURNAL_GUARD)
    op.execute(_LEDGER_LINE_GUARD)
    op.execute(
        "REVOKE ALL ON FUNCTION "
        "mod_accounting.require_ledger_line_is_journal_line() FROM PUBLIC"
    )
    op.execute(
        "CREATE TRIGGER posted_ledger_lines_as_journal BEFORE INSERT ON "
        "mod_accounting.posted_ledger_lines FOR EACH ROW EXECUTE FUNCTION "
        "mod_accounting.require_ledger_line_is_journal_line()"
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    """Columns go back while nothing uses the new ones. The stricter
    guards stay: they hold for the old code too."""
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_accounting.journal_entries "
            "WHERE status IN ('SUBMITTED','APPROVED') OR approved_by IS NOT NULL) "
            "OR EXISTS (SELECT 1 FROM mod_accounting.accounts WHERE is_cash) "
            "OR EXISTS (SELECT 1 FROM mod_accounting.refused_bookings)"
        )
    ):
        raise RuntimeError(
            "cannot downgrade ac_0007: sent-in or approved journals or cash "
            "accounts exist"
        )
    op.drop_table("refused_bookings", schema=_SCHEMA)
    _status_check("'DRAFT','POSTED','REVERSED','VOID'")
    for name in ("approved_at", "approved_by", "made_by"):
        op.drop_column("journal_entries", name, schema=_SCHEMA)
    op.drop_column("accounts", "is_cash", schema=_SCHEMA)
    op.drop_constraint(
        "fk_journal_lines_tenant_journal",
        "journal_lines",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    _journal_key("fk_journal_lines_tenant_journal", "CASCADE")
