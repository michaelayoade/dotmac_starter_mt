"""A supplier pays money back: of a credit's unused amount or of an advance.

The two functions pa_0010 wrote count refunds that stand as well; a refund
reversed gives the credit its amount back, from the rows.

Revision ID: pa_0017_refunds
Revises: pa_0016_tax_on_bills
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0017_refunds"
down_revision = "pa_0016_tax_on_bills"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_T = "supplier_refunds"
_FIGURE = sa.Numeric(20, 6)

_GIVE_BACK = """
CREATE OR REPLACE FUNCTION mod_payables.give_credit_back()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
  used RECORD;
  note RECORD;
  from_rows numeric;
BEGIN
  SELECT credit_note_id, amount INTO STRICT used
    FROM mod_payables.credit_applications
    WHERE tenant_id=NEW.tenant_id AND id=NEW.application_id;
  SELECT id, status, total_amount, available_amount INTO STRICT note
    FROM mod_payables.credit_notes
    WHERE tenant_id=NEW.tenant_id AND id=used.credit_note_id FOR UPDATE;
  IF note.status<>'APPROVED' OR EXISTS (
       SELECT 1 FROM mod_payables.credit_note_reversals w
       WHERE w.tenant_id=NEW.tenant_id AND w.credit_note_id=note.id)
     OR EXISTS (
       SELECT 1 FROM mod_payables.historical_credit_receipts h
       WHERE h.tenant_id=NEW.tenant_id AND h.credit_note_id=note.id) THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='this use of a credit cannot be taken back';
  END IF;
  SELECT note.total_amount - coalesce(sum(a.amount),0)
      - coalesce((
        SELECT sum(f.refunded) FROM mod_payables.supplier_refunds f
        JOIN mod_payables.supplier_credits c
          ON c.tenant_id=f.tenant_id AND c.id=f.credit
        WHERE f.tenant_id=NEW.tenant_id AND f.status='recorded'
          AND upper(c.number)=(
            SELECT n.number FROM mod_payables.credit_notes n
            WHERE n.tenant_id=NEW.tenant_id AND n.id=note.id)
      ),0) INTO from_rows
    FROM mod_payables.credit_applications a
    WHERE a.tenant_id=NEW.tenant_id AND a.credit_note_id=note.id
      AND NOT EXISTS (
        SELECT 1 FROM mod_payables.credit_application_reversals r
        WHERE r.tenant_id=a.tenant_id AND r.application_id=a.id);
  -- fail closed where the stored figure and the rows already differ
  IF from_rows <> note.available_amount + used.amount THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='the rows of this credit do not add up';
  END IF;
  UPDATE mod_payables.credit_notes
    SET available_amount=from_rows, updated_at=NEW.reversed_at
    WHERE tenant_id=NEW.tenant_id AND id=note.id;
  RETURN NEW;
END; $$;
"""

_PROTECT = """
CREATE OR REPLACE FUNCTION mod_payables.protect_payables_document()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP='INSERT' THEN
            IF NEW.status<>'DRAFT' THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a payables document must begin as draft';
            END IF;
            RETURN NEW;
          END IF;
          IF TG_OP='DELETE' AND OLD.status<>'DRAFT' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='submitted payables documents cannot be deleted';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='DRAFT' THEN
            IF NEW.status='DRAFT' THEN RETURN NEW; END IF;
            IF NEW.status='SUBMITTED'
               AND (to_jsonb(NEW)-ARRAY['status','submitted_by','submitted_at','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','submitted_by','submitted_at','updated_at']) THEN
              RETURN NEW;
            END IF;
            IF NEW.status='VOID'
               AND (to_jsonb(NEW)-ARRAY['status','void_reason','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','void_reason','updated_at']) THEN
              RETURN NEW;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid draft payables document transition';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='SUBMITTED' THEN
            IF NEW.status='APPROVED'
               AND (to_jsonb(NEW)-ARRAY['status','available_amount','approval_reference','approved_by','approved_at','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','available_amount','approval_reference','approved_by','approved_at','updated_at']) THEN
              RETURN NEW;
            END IF;
            IF NEW.status='VOID'
               AND (to_jsonb(NEW)-ARRAY['status','void_reason','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','void_reason','updated_at']) THEN
              RETURN NEW;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid submitted payables document transition';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='APPROVED' THEN
            IF TG_TABLE_NAME='credit_notes' THEN
              IF NEW.status='APPROVED'
                 AND (NEW.available_amount<=OLD.available_amount
                   -- a rise only from inside the trigger of a use taken back,
                   -- and only to what the rows say
                   OR (pg_trigger_depth()>1 AND NEW.available_amount =
                       NEW.total_amount - coalesce((
                         SELECT sum(a.amount) FROM mod_payables.credit_applications a
                         WHERE a.tenant_id=NEW.tenant_id AND a.credit_note_id=NEW.id
                           AND NOT EXISTS (
                             SELECT 1 FROM mod_payables.credit_application_reversals r
                             WHERE r.tenant_id=a.tenant_id AND r.application_id=a.id)
                       ),0)
      - coalesce((
        SELECT sum(f.refunded) FROM mod_payables.supplier_refunds f
        JOIN mod_payables.supplier_credits c
          ON c.tenant_id=f.tenant_id AND c.id=f.credit
        WHERE f.tenant_id=NEW.tenant_id AND f.status='recorded'
          AND upper(c.number)=(
            SELECT n.number FROM mod_payables.credit_notes n
            WHERE n.tenant_id=NEW.tenant_id AND n.id=NEW.id)
      ),0)))
                 AND (to_jsonb(NEW)-ARRAY['available_amount','updated_at'])
                   = (to_jsonb(OLD)-ARRAY['available_amount','updated_at']) THEN
                RETURN NEW;
              END IF;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='approved payables document is immutable';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='VOID' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='void payables document is immutable';
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END; $$;
"""

_REFUND_BACK = """
CREATE FUNCTION mod_payables.give_refund_back()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
  note RECORD;
  from_rows numeric;
BEGIN
  SELECT n.id, n.status, n.total_amount, n.available_amount INTO STRICT note
    FROM mod_payables.credit_notes n
    JOIN mod_payables.supplier_credits c
      ON c.tenant_id=n.tenant_id AND upper(c.number)=n.number
    WHERE c.tenant_id=NEW.tenant_id AND c.id=NEW.credit FOR UPDATE OF n;
  IF note.status<>'APPROVED' THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='this refund cannot be taken back';
  END IF;
  SELECT note.total_amount - coalesce(sum(a.amount),0)
      - coalesce((
        SELECT sum(f.refunded) FROM mod_payables.supplier_refunds f
        JOIN mod_payables.supplier_credits c
          ON c.tenant_id=f.tenant_id AND c.id=f.credit
        WHERE f.tenant_id=NEW.tenant_id AND f.status='recorded'
          AND upper(c.number)=(
            SELECT n.number FROM mod_payables.credit_notes n
            WHERE n.tenant_id=NEW.tenant_id AND n.id=note.id)
      ),0) INTO from_rows
    FROM mod_payables.credit_applications a
    WHERE a.tenant_id=NEW.tenant_id AND a.credit_note_id=note.id
      AND NOT EXISTS (
        SELECT 1 FROM mod_payables.credit_application_reversals r
        WHERE r.tenant_id=a.tenant_id AND r.application_id=a.id);
  -- fail closed where the stored figure and the rows already differ
  IF from_rows <> note.available_amount + NEW.refunded THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='the rows of this credit do not add up';
  END IF;
  UPDATE mod_payables.credit_notes
    SET available_amount=from_rows, updated_at=NEW.updated_at
    WHERE tenant_id=NEW.tenant_id AND id=note.id;
  RETURN NEW;
END; $$;
"""

_GIVE_BACK_AS_IT_WAS = """
CREATE OR REPLACE FUNCTION mod_payables.give_credit_back()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
  used RECORD;
  note RECORD;
  from_rows numeric;
BEGIN
  SELECT credit_note_id, amount INTO STRICT used
    FROM mod_payables.credit_applications
    WHERE tenant_id=NEW.tenant_id AND id=NEW.application_id;
  SELECT id, status, total_amount, available_amount INTO STRICT note
    FROM mod_payables.credit_notes
    WHERE tenant_id=NEW.tenant_id AND id=used.credit_note_id FOR UPDATE;
  IF note.status<>'APPROVED' OR EXISTS (
       SELECT 1 FROM mod_payables.credit_note_reversals w
       WHERE w.tenant_id=NEW.tenant_id AND w.credit_note_id=note.id)
     OR EXISTS (
       SELECT 1 FROM mod_payables.historical_credit_receipts h
       WHERE h.tenant_id=NEW.tenant_id AND h.credit_note_id=note.id) THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='this use of a credit cannot be taken back';
  END IF;
  SELECT note.total_amount - coalesce(sum(a.amount),0) INTO from_rows
    FROM mod_payables.credit_applications a
    WHERE a.tenant_id=NEW.tenant_id AND a.credit_note_id=note.id
      AND NOT EXISTS (
        SELECT 1 FROM mod_payables.credit_application_reversals r
        WHERE r.tenant_id=a.tenant_id AND r.application_id=a.id);
  -- fail closed where the stored figure and the rows already differ
  IF from_rows <> note.available_amount + used.amount THEN
    RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='the rows of this credit do not add up';
  END IF;
  UPDATE mod_payables.credit_notes
    SET available_amount=from_rows, updated_at=NEW.reversed_at
    WHERE tenant_id=NEW.tenant_id AND id=note.id;
  RETURN NEW;
END; $$;
"""

_PROTECT_AS_IT_WAS = """
CREATE OR REPLACE FUNCTION mod_payables.protect_payables_document()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
          IF TG_OP='INSERT' THEN
            IF NEW.status<>'DRAFT' THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a payables document must begin as draft';
            END IF;
            RETURN NEW;
          END IF;
          IF TG_OP='DELETE' AND OLD.status<>'DRAFT' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='submitted payables documents cannot be deleted';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='DRAFT' THEN
            IF NEW.status='DRAFT' THEN RETURN NEW; END IF;
            IF NEW.status='SUBMITTED'
               AND (to_jsonb(NEW)-ARRAY['status','submitted_by','submitted_at','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','submitted_by','submitted_at','updated_at']) THEN
              RETURN NEW;
            END IF;
            IF NEW.status='VOID'
               AND (to_jsonb(NEW)-ARRAY['status','void_reason','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','void_reason','updated_at']) THEN
              RETURN NEW;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid draft payables document transition';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='SUBMITTED' THEN
            IF NEW.status='APPROVED'
               AND (to_jsonb(NEW)-ARRAY['status','available_amount','approval_reference','approved_by','approved_at','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','available_amount','approval_reference','approved_by','approved_at','updated_at']) THEN
              RETURN NEW;
            END IF;
            IF NEW.status='VOID'
               AND (to_jsonb(NEW)-ARRAY['status','void_reason','updated_at'])
                 = (to_jsonb(OLD)-ARRAY['status','void_reason','updated_at']) THEN
              RETURN NEW;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid submitted payables document transition';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='APPROVED' THEN
            IF TG_TABLE_NAME='credit_notes' THEN
              IF NEW.status='APPROVED'
                 AND (NEW.available_amount<=OLD.available_amount
                   -- a rise only from inside the trigger of a use taken back,
                   -- and only to what the rows say
                   OR (pg_trigger_depth()>1 AND NEW.available_amount =
                       NEW.total_amount - coalesce((
                         SELECT sum(a.amount) FROM mod_payables.credit_applications a
                         WHERE a.tenant_id=NEW.tenant_id AND a.credit_note_id=NEW.id
                           AND NOT EXISTS (
                             SELECT 1 FROM mod_payables.credit_application_reversals r
                             WHERE r.tenant_id=a.tenant_id AND r.application_id=a.id)
                       ),0)))
                 AND (to_jsonb(NEW)-ARRAY['available_amount','updated_at'])
                   = (to_jsonb(OLD)-ARRAY['available_amount','updated_at']) THEN
                RETURN NEW;
              END IF;
            END IF;
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='approved payables document is immutable';
          END IF;
          IF TG_OP='UPDATE' AND OLD.status='VOID' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='void payables document is immutable';
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END; $$;
"""


def _stamp(name: str) -> Any:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    )


def _key(column: str, target: str) -> None:
    op.create_foreign_key(
        f"fk_{_T}_{column}",
        _T,
        target,
        ["tenant_id", column],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{_T}_{column}", _T, ["tenant_id", column], schema=_S)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _T,
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("credit", sa.Uuid(), nullable=True),
        sa.Column("advance", sa.Uuid(), nullable=True),
        sa.Column("refunded_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("refunded", _FIGURE, nullable=False),
        sa.Column("received_into", sa.Uuid(), nullable=True),
        sa.Column("received_into_name", sa.String(200), nullable=True),
        sa.Column("received_account", sa.String(240), nullable=True),
        sa.Column("rate", _FIGURE, nullable=True),
        sa.Column("rate_reason", sa.String(240), nullable=True),
        sa.Column("reference", sa.String(120), nullable=True),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_T}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_T}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "number", name=f"uq_{_T}_number"),
        sa.CheckConstraint(
            "status IN ('draft', 'recorded', 'cancelled', 'reversed')",
            name=f"ck_{_T}_status",
        ),
        sa.CheckConstraint(
            "(credit IS NULL) <> (advance IS NULL)", name=f"ck_{_T}_one_of"
        ),
        sa.CheckConstraint("refunded >= 0", name=f"ck_{_T}_refunded"),
        schema=_S,
    )
    where = f"{_S}.{_T}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_T}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")
    op.create_foreign_key(
        f"fk_{_T}_supplier",
        _T,
        "parties",
        ["tenant_id", "supplier"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{_T}_supplier", _T, ["tenant_id", "supplier"], schema=_S)
    _key("credit", "supplier_credits")
    _key("advance", "supplier_advances")
    op.add_column("supplier_advances", sa.Column("refunded", _FIGURE), schema=_S)
    op.create_check_constraint(
        "ck_supplier_advances_refunded",
        "supplier_advances",
        "refunded IS NULL OR (refunded >= 0 AND refunded + coalesce(used, 0) <= paid)",
        schema=_S,
    )
    op.execute(_GIVE_BACK)
    op.execute(_PROTECT)
    op.execute(_REFUND_BACK)
    op.execute(
        f"CREATE TRIGGER give_refund_back AFTER UPDATE OF status ON {where} "
        "FOR EACH ROW WHEN (OLD.status='recorded' AND NEW.status='reversed' "
        "AND NEW.credit IS NOT NULL) "
        "EXECUTE FUNCTION mod_payables.give_refund_back()"
    )


def downgrade() -> None:
    held = sa.select(sa.literal(1)).select_from(sa.table(_T, schema=_S))
    if op.get_bind().scalar(held.limit(1)):
        raise RuntimeError(f"{_T} holds records: nothing is taken away")
    op.execute(_GIVE_BACK_AS_IT_WAS)
    op.execute(_PROTECT_AS_IT_WAS)
    op.drop_table(_T, schema=_S)
    op.execute("DROP FUNCTION mod_payables.give_refund_back()")
    op.drop_constraint("ck_supplier_advances_refunded", "supplier_advances", schema=_S)
    op.drop_column("supplier_advances", "refunded", schema=_S)
