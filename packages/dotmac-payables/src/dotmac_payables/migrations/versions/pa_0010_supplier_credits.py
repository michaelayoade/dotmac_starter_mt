"""Credit notes from suppliers, typed by hand.

Revision ID: pa_0010_supplier_credits
Revises: pa_0009_supplier_terms
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "pa_0010_supplier_credits"
down_revision = "pa_0009_supplier_terms"
branch_labels = None
depends_on = None

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)


_GIVE_BACK = """
CREATE FUNCTION mod_payables.give_credit_back()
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

#: pa_0001's protection, with one more way for an approved note's available
#: amount to rise: from the rows, inside the trigger above.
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
                 AND NEW.available_amount<=OLD.available_amount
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


def _record(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        *parts,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        schema=_S,
    )
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def _link(table: str, column: str, target: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_{column}",
        table,
        target,
        ["tenant_id", column],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{table}_{column}", table, ["tenant_id", column], schema=_S)


def upgrade() -> None:
    _record(
        "supplier_credits",
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("supplier_number", sa.String(120), nullable=False),
        sa.Column("credited_on", sa.Date(), nullable=False),
        sa.Column("bill", sa.Uuid(), nullable=True),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("rate", _FIGURE, nullable=True),
        sa.Column("liability_account", sa.String(36), nullable=False),
        sa.Column("explanation", sa.String(500), nullable=False),
        sa.Column("return_number", sa.String(60), nullable=True),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.CheckConstraint(
            "status IN ('draft', 'booked', 'cancelled', 'reversed')",
            name="ck_supplier_credits_status",
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_supplier_credits_number"),
    )
    _link("supplier_credits", "bill", "supplier_bills")
    op.create_foreign_key(
        "fk_supplier_credits_supplier",
        "supplier_credits",
        "parties",
        ["tenant_id", "supplier"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_supplier_credits_supplier",
        "supplier_credits",
        ["tenant_id", "supplier"],
        schema=_S,
    )
    _record(
        "supplier_credit_lines",
        sa.Column("credit", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("credited", _FIGURE, nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("unit_price", _FIGURE, nullable=False),
        sa.Column("tax", _FIGURE, nullable=True),
        sa.Column("expense_account", sa.String(36), nullable=False),
        sa.Column("tax_account", sa.String(36), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("project_name", sa.String(200), nullable=True),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("vehicle_name", sa.String(200), nullable=True),
        sa.CheckConstraint("credited >= 0", name="ck_supplier_credit_lines_credited"),
        sa.UniqueConstraint(
            "tenant_id", "credit", "line", name="uq_supplier_credit_lines_line"
        ),
    )
    _link("supplier_credit_lines", "credit", "supplier_credits")
    _record(
        "supplier_credit_uses",
        sa.Column("credit", sa.Uuid(), nullable=False),
        sa.Column("bill", sa.Uuid(), nullable=False),
        sa.Column("used_on", sa.Date(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("taken", _FIGURE, nullable=False),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        sa.Column("applications", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'applied', 'cancelled', 'reversed')",
            name="ck_supplier_credit_uses_status",
        ),
        sa.CheckConstraint("taken >= 0", name="ck_supplier_credit_uses_taken"),
    )
    _link("supplier_credit_uses", "credit", "supplier_credits")
    _link("supplier_credit_uses", "bill", "supplier_bills")
    _reversals()
    _taking_back()


def _taking_back() -> None:
    """One use of a credit taken back: an append-only row, and the database
    sets what is available from the rows."""
    name = "credit_application_reversals"
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(2000), nullable=False),
        sa.Column("reversed_by", sa.String(255), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            [f"{_S}.credit_applications.tenant_id", f"{_S}.credit_applications.id"],
            name="fk_credit_application_reversals_application",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "application_id",
            name="uq_credit_application_reversals_application",
        ),
        schema=_S,
    )
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user;")
    op.execute(
        f"CREATE TRIGGER {name}_immutable BEFORE UPDATE OR DELETE ON {where} "
        "FOR EACH ROW EXECUTE FUNCTION "
        "mod_payables.protect_immutable_payables_evidence();"
    )
    op.execute(_GIVE_BACK)
    op.execute("REVOKE ALL ON FUNCTION mod_payables.give_credit_back() FROM PUBLIC;")
    op.execute(
        f"CREATE TRIGGER {name}_give_back AFTER INSERT ON {where} "
        "FOR EACH ROW EXECUTE FUNCTION mod_payables.give_credit_back();"
    )
    op.execute(_PROTECT)


def _reversals() -> None:
    """Append-only, like the applications it speaks of."""
    name = "credit_note_reversals"
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("credit_note_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(2000), nullable=False),
        sa.Column("reversed_by", sa.String(255), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"],
            [f"{_S}.credit_notes.tenant_id", f"{_S}.credit_notes.id"],
            name="fk_credit_note_reversals_note",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "credit_note_id", name="uq_credit_note_reversals_note"
        ),
        schema=_S,
    )
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user;")
    op.execute(
        f"CREATE TRIGGER {name}_immutable BEFORE UPDATE OR DELETE ON {where} "
        "FOR EACH ROW EXECUTE FUNCTION "
        "mod_payables.protect_immutable_payables_evidence();"
    )


def downgrade() -> None:
    op.execute(_PROTECT_AS_IT_WAS)
    op.drop_table("credit_application_reversals", schema=_S)
    op.execute("DROP FUNCTION mod_payables.give_credit_back()")
    op.drop_table("credit_note_reversals", schema=_S)
    op.drop_table("supplier_credit_uses", schema=_S)
    op.drop_table("supplier_credit_lines", schema=_S)
    op.drop_table("supplier_credits", schema=_S)
