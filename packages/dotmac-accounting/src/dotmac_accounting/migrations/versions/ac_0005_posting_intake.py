"""Posting-intake rows and reconciliation windows (GAP-7 A1).

Revision ID: ac_0005_posting_intake
Revises: ac_0004_account_maintenance
Create Date: 2026-12-09

Adds ``posting_intake_rows`` (one row per received
``accounting.posting.consequence.v1``) and ``posting_intake_windows`` (per-owner
UTC-day count + chained-digest reconciliation). Contract and schema only: the
intake engine that writes them is a later change.

Immutability, enforced by the database:

* rows and windows are never deleted (a posted financial record is corrected by
  a reversal consequence, never removed);
* a row's identity, digest, payload and every other evidence column never
  change; the runtime role is granted INSERT and a column-limited UPDATE of the
  state columns only, and no DELETE;
* ``posted``, ``no_posting`` and ``refused`` are terminal; ``waiting`` may only
  move forward; a row becomes ``posted`` only against a POSTED or REVERSED
  journal carrying exactly its source identity;
* a reconciled window's summary never changes (only ``last_checked_at``); the
  one exception is the move to ``mismatch`` when the two sides now differ, so a
  back-dated fact that lands in a reconciled day is recorded, not hidden;
* ``posted`` also binds the journal's ``source_fingerprint`` to the row's, so a
  journal booked from a different fact digest (for example a predecessor
  writer's) is an integrity conflict, never a posting.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ac_0005_posting_intake"
down_revision = "ac_0004_account_maintenance"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_ROWS = "posting_intake_rows"
_WINDOWS = "posting_intake_windows"

_STATES = ("received", "posted", "no_posting", "waiting", "refused")
_WAITING = (
    "account_unmapped",
    "period_not_open",
    "predecessor_pending",
    "source_window_open",
    "fx_unsupported",
)
_REFUSALS = (
    "integrity_digest_conflict",
    "unbalanced",
    "undeclared_role",
    "opening_after_seal",
    "role_key_mismatch",
    "negation_mismatch",
    "currency_inconsistent",
)
_WINDOW_STATES = ("open", "reconciled", "mismatch")

_ROW_MUTABLE = (
    "state",
    "waiting_reason",
    "refusal_reason",
    "wait_detail",
    "journal_id",
    "predecessor",
    "posting_date",
    "moved_reason",
    "transfer_suppressed",
    "timing_digest",
    "approval_reference",
    "attempts",
    "last_attempt_at",
    "next_attempt_at",
    "state_changed_at",
    "resolved_at",
)
_WINDOW_MUTABLE = (
    "state",
    "intake_count",
    "intake_digest",
    "producer_count",
    "producer_digest",
    "reconciled_at",
    "last_checked_at",
    "updated_at",
)

_ROW_GUARD = """
        CREATE FUNCTION mod_accounting.protect_posting_intake_row()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake rows are never deleted';
          END IF;
          IF TG_OP = 'INSERT' THEN
            IF NEW.state NOT IN ('received','refused') THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake rows are created received or refused';
            END IF;
            RETURN NEW;
          END IF;
          IF NEW.id<>OLD.id OR NEW.tenant_id<>OLD.tenant_id
             OR NEW.owner<>OLD.owner OR NEW.document_kind<>OLD.document_kind
             OR NEW.document_id<>OLD.document_id OR NEW.version<>OLD.version
             OR NEW.source_fingerprint<>OLD.source_fingerprint
             OR NEW.consequence_digest<>OLD.consequence_digest
             OR NEW.partition_key<>OLD.partition_key
             OR NEW.sequence IS DISTINCT FROM OLD.sequence
             OR NEW.occurred_at<>OLD.occurred_at OR NEW.committed_at<>OLD.committed_at
             OR NEW.business_date<>OLD.business_date
             OR NEW.currency<>OLD.currency OR NEW.minor_units<>OLD.minor_units
             OR NEW.disposition<>OLD.disposition
             OR NEW.reason_code IS DISTINCT FROM OLD.reason_code
             OR NEW.reverses_owner IS DISTINCT FROM OLD.reverses_owner
             OR NEW.reverses_document_kind IS DISTINCT FROM OLD.reverses_document_kind
             OR NEW.reverses_document_id IS DISTINCT FROM OLD.reverses_document_id
             OR NEW.reverses_version IS DISTINCT FROM OLD.reverses_version
             OR NEW.exact_negation<>OLD.exact_negation
             OR NEW.payload IS DISTINCT FROM OLD.payload
             OR NEW.received_at<>OLD.received_at THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake evidence is immutable';
          END IF;
          IF OLD.state IN ('posted','no_posting','refused') THEN
            IF NEW IS DISTINCT FROM OLD THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake terminal state is terminal';
            END IF;
            RETURN NEW;
          END IF;
          IF OLD.state = 'waiting' AND NEW.state = 'received' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake state cannot move back to received';
          END IF;
          IF NEW.state = 'posted' AND NOT EXISTS (
            SELECT 1 FROM mod_accounting.journal_entries journal
            WHERE journal.tenant_id=NEW.tenant_id AND journal.id=NEW.journal_id
              AND journal.source_owner=NEW.owner
              AND journal.source_document_kind=NEW.document_kind
              AND journal.source_document_id=NEW.document_id
              AND journal.source_version=NEW.version
              AND journal.source_fingerprint=NEW.source_fingerprint
              AND journal.status IN ('POSTED','REVERSED')
          ) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake row can be posted only against its own posted journal';
          END IF;
          RETURN NEW;
        END; $$;
"""

_WINDOW_GUARD = """
        CREATE FUNCTION mod_accounting.protect_posting_intake_window()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake windows are never deleted';
          END IF;
          IF TG_OP = 'INSERT' THEN
            RETURN NEW;
          END IF;
          IF NEW.id<>OLD.id OR NEW.tenant_id<>OLD.tenant_id OR NEW.owner<>OLD.owner
             OR NEW.window_date<>OLD.window_date OR NEW.created_at<>OLD.created_at THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake window identity is immutable';
          END IF;
          IF OLD.state = 'reconciled' THEN
            IF NEW.state = 'mismatch'
               AND NEW.producer_count IS NOT DISTINCT FROM OLD.producer_count
               AND NEW.producer_digest IS NOT DISTINCT FROM OLD.producer_digest
               AND NEW.reconciled_at IS NOT DISTINCT FROM OLD.reconciled_at
               AND (NEW.intake_count IS DISTINCT FROM NEW.producer_count
                    OR NEW.intake_digest IS DISTINCT FROM NEW.producer_digest) THEN
              RETURN NEW;
            END IF;
            IF NEW.state<>OLD.state OR NEW.intake_count<>OLD.intake_count
               OR NEW.intake_digest<>OLD.intake_digest
               OR NEW.producer_count IS DISTINCT FROM OLD.producer_count
               OR NEW.producer_digest IS DISTINCT FROM OLD.producer_digest
               OR NEW.reconciled_at IS DISTINCT FROM OLD.reconciled_at THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='posting intake reconciled window is immutable';
            END IF;
          END IF;
          RETURN NEW;
        END; $$;
"""


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _tenant_fk(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE", name=name
    )


def upgrade() -> None:
    ts = sa.DateTime(timezone=True)
    op.create_table(
        _ROWS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("document_kind", sa.String(120), nullable=False),
        sa.Column("document_id", sa.String(255), nullable=False),
        sa.Column("version", sa.String(120), nullable=False),
        sa.Column("source_fingerprint", sa.String(64), nullable=False),
        sa.Column("consequence_digest", sa.String(64), nullable=False),
        sa.Column("partition_key", sa.String(255), nullable=False),
        sa.Column("sequence", postgresql.JSONB(), nullable=False),
        sa.Column("occurred_at", ts, nullable=False),
        sa.Column("committed_at", ts, nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("disposition", sa.String(24), nullable=False),
        sa.Column("reason_code", sa.String(64)),
        sa.Column("reverses_owner", sa.String(120)),
        sa.Column("reverses_document_kind", sa.String(120)),
        sa.Column("reverses_document_id", sa.String(255)),
        sa.Column("reverses_version", sa.String(120)),
        sa.Column(
            "exact_negation", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="received"),
        sa.Column("waiting_reason", sa.String(32)),
        sa.Column("refusal_reason", sa.String(40)),
        sa.Column("wait_detail", postgresql.JSONB()),
        sa.Column("journal_id", sa.Uuid()),
        sa.Column("predecessor", sa.String(120)),
        sa.Column("posting_date", sa.Date()),
        sa.Column("moved_reason", sa.String(40)),
        sa.Column(
            "transfer_suppressed", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("timing_digest", sa.String(64)),
        sa.Column("approval_reference", sa.String(255)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", ts),
        sa.Column("next_attempt_at", ts),
        sa.Column("received_at", ts, nullable=False, server_default=sa.func.now()),
        sa.Column("state_changed_at", ts, nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", ts),
        _tenant_fk("fk_posting_intake_rows_tenant"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_posting_intake_rows_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "document_kind",
            "document_id",
            "version",
            name="uq_posting_intake_rows_source_identity",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [
                "mod_accounting.journal_entries.tenant_id",
                "mod_accounting.journal_entries.id",
            ],
            ondelete="RESTRICT",
            name="fk_posting_intake_rows_tenant_journal",
        ),
        sa.CheckConstraint(_in("state", _STATES), name="ck_posting_intake_rows_state"),
        sa.CheckConstraint(
            _in("disposition", ("post", "no_posting", "opening")),
            name="ck_posting_intake_rows_disposition",
        ),
        sa.CheckConstraint(
            "(state = 'waiting') = (waiting_reason IS NOT NULL)",
            name="ck_posting_intake_rows_waiting_reason",
        ),
        sa.CheckConstraint(
            "waiting_reason IS NULL OR " + _in("waiting_reason", _WAITING),
            name="ck_posting_intake_rows_waiting_vocab",
        ),
        sa.CheckConstraint(
            "(state = 'refused') = (refusal_reason IS NOT NULL)",
            name="ck_posting_intake_rows_refusal_reason",
        ),
        sa.CheckConstraint(
            "refusal_reason IS NULL OR " + _in("refusal_reason", _REFUSALS),
            name="ck_posting_intake_rows_refusal_vocab",
        ),
        sa.CheckConstraint(
            "(state = 'posted') = (journal_id IS NOT NULL)",
            name="ck_posting_intake_rows_posted_journal",
        ),
        sa.CheckConstraint(
            "(state IN ('posted','no_posting','refused')) = (resolved_at IS NOT NULL)",
            name="ck_posting_intake_rows_resolved",
        ),
        sa.CheckConstraint(
            "(reverses_owner IS NULL) = (reverses_document_kind IS NULL) "
            "AND (reverses_owner IS NULL) = (reverses_document_id IS NULL) "
            "AND (reverses_owner IS NULL) = (reverses_version IS NULL)",
            name="ck_posting_intake_rows_reverses_all_or_none",
        ),
        sa.CheckConstraint(
            "NOT exact_negation OR reverses_owner IS NOT NULL",
            name="ck_posting_intake_rows_negation_needs_reverses",
        ),
        sa.CheckConstraint(
            "length(source_fingerprint) = 64 AND length(consequence_digest) = 64",
            name="ck_posting_intake_rows_digest_length",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND transfer_suppressed >= 0",
            name="ck_posting_intake_rows_counters",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_posting_intake_rows_partition",
        _ROWS,
        ["tenant_id", "owner", "partition_key", "occurred_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_posting_intake_rows_due",
        _ROWS,
        ["tenant_id", "state", "next_attempt_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_posting_intake_rows_business_date",
        _ROWS,
        ["tenant_id", "business_date"],
        schema=_SCHEMA,
    )
    op.create_table(
        _WINDOWS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("window_date", sa.Date(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="open"),
        sa.Column("intake_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("intake_digest", sa.String(64), nullable=False),
        sa.Column("producer_count", sa.Integer()),
        sa.Column("producer_digest", sa.String(64)),
        sa.Column("reconciled_at", ts),
        sa.Column("last_checked_at", ts),
        sa.Column("created_at", ts, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", ts, nullable=False, server_default=sa.func.now()),
        _tenant_fk("fk_posting_intake_windows_tenant"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_posting_intake_windows_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "owner", "window_date", name="uq_posting_intake_windows_day"
        ),
        sa.CheckConstraint(
            _in("state", _WINDOW_STATES), name="ck_posting_intake_windows_state"
        ),
        sa.CheckConstraint(
            "state <> 'reconciled' OR (producer_count = intake_count "
            "AND producer_digest = intake_digest AND reconciled_at IS NOT NULL)",
            name="ck_posting_intake_windows_reconciled_equal",
        ),
        sa.CheckConstraint(
            "intake_count >= 0 AND (producer_count IS NULL OR producer_count >= 0)",
            name="ck_posting_intake_windows_counts",
        ),
        schema=_SCHEMA,
    )
    op.execute(_ROW_GUARD)
    op.execute(_WINDOW_GUARD)
    op.execute(
        "REVOKE ALL ON FUNCTION mod_accounting.protect_posting_intake_row() FROM PUBLIC;"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION mod_accounting.protect_posting_intake_window() FROM PUBLIC;"
    )
    op.execute(
        "CREATE TRIGGER posting_intake_rows_guard BEFORE INSERT OR UPDATE OR DELETE ON mod_accounting.posting_intake_rows FOR EACH ROW EXECUTE FUNCTION mod_accounting.protect_posting_intake_row();"
    )
    op.execute(
        "CREATE TRIGGER posting_intake_windows_guard BEFORE INSERT OR UPDATE OR DELETE ON mod_accounting.posting_intake_windows FOR EACH ROW EXECUTE FUNCTION mod_accounting.protect_posting_intake_window();"
    )
    op.execute(
        "ALTER TABLE mod_accounting.posting_intake_rows ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_accounting.posting_intake_rows FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY posting_intake_rows_tenant_isolation ON mod_accounting.posting_intake_rows USING (tenant_id=public.app_current_tenant_id()) WITH CHECK (tenant_id=public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT ON mod_accounting.posting_intake_rows TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_accounting.posting_intake_windows ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_accounting.posting_intake_windows FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY posting_intake_windows_tenant_isolation ON mod_accounting.posting_intake_windows USING (tenant_id=public.app_current_tenant_id()) WITH CHECK (tenant_id=public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT ON mod_accounting.posting_intake_windows TO app_user;"
    )
    op.execute(
        f"GRANT UPDATE ({', '.join(_ROW_MUTABLE)}) ON mod_accounting.{_ROWS} TO app_user;"
    )
    op.execute(
        f"GRANT UPDATE ({', '.join(_WINDOW_MUTABLE)}) ON mod_accounting.{_WINDOWS} TO app_user;"
    )


def downgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    # FORCE RLS filters a table owner without BYPASSRLS to zero rows when the
    # tenant setting is unset, which would make the evidence probe below read
    # "empty". With row_security off Postgres errors instead of filtering, so
    # the probe fails closed.
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    op.execute(f"LOCK TABLE mod_accounting.{_ROWS} IN ACCESS EXCLUSIVE MODE")
    op.execute(f"LOCK TABLE mod_accounting.{_WINDOWS} IN ACCESS EXCLUSIVE MODE")
    # Intake rows and windows are the only evidence of what was received and
    # why; dropping them would erase it (the ac_0004 / pa_0003 policy).
    for table, probe in (
        (_ROWS, "SELECT EXISTS (SELECT 1 FROM mod_accounting.posting_intake_rows)"),
        (
            _WINDOWS,
            "SELECT EXISTS (SELECT 1 FROM mod_accounting.posting_intake_windows)",
        ),
    ):
        if bind.scalar(sa.text(probe)):
            raise RuntimeError(f"cannot downgrade ac_0005: {table} holds evidence")
    op.execute(
        "DROP TRIGGER IF EXISTS posting_intake_windows_guard ON mod_accounting.posting_intake_windows;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS posting_intake_rows_guard ON mod_accounting.posting_intake_rows;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS mod_accounting.protect_posting_intake_window();"
    )
    op.execute("DROP FUNCTION IF EXISTS mod_accounting.protect_posting_intake_row();")
    op.drop_table(_WINDOWS, schema=_SCHEMA)
    op.drop_table(_ROWS, schema=_SCHEMA)
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )
