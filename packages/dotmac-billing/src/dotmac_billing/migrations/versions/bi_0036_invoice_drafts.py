"""The invoice somebody types, before it is issued (tenant plane).

Drafted from the records' definitions (invoice_drafts, invoice_draft_lines);
the two rules below are written by hand.

Revision ID: bi_0036_invoice_drafts
Revises: bi_0035_pay_back

Two new tables. Nothing existing changes. A draft and its lines are changed and
removed freely until it is issued; from then on the database refuses.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0036_invoice_drafts"
down_revision = "bi_0035_pay_back"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_DRAFTS = "invoice_drafts"
_LINES = "invoice_draft_lines"


def _common() -> list[sa.Column]:
    return [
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
    ]


def _key(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    ]


def _within(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


def _rows(table: str) -> None:
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{table}
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_user;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _DRAFTS,
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("series_code", sa.String(80), nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("status", sa.String(6), server_default="draft", nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=True),
        *_common(),
        *_key(_DRAFTS),
        sa.UniqueConstraint(
            "tenant_id", "invoice_id", name="uq_invoice_drafts_invoice"
        ),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$'", name="ck_invoice_drafts_currency_code"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'issued')", name="ck_invoice_drafts_status"
        ),
        _within(_DRAFTS, "billing_account_id", "billing_accounts"),
        _within(_DRAFTS, "invoice_id", "documents"),
        schema=_SCHEMA,
    )
    for column in ("billing_account_id", "invoice_id"):
        op.create_index(
            f"ix_{_DRAFTS}_{column}", _DRAFTS, ["tenant_id", column], schema=_SCHEMA
        )
    op.create_table(
        _LINES,
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("what_for", sa.String(12), server_default="service", nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("period_from", sa.Date(), nullable=True),
        sa.Column("period_to", sa.Date(), nullable=True),
        sa.Column("quantity", sa.Numeric(20, 6), nullable=False),
        sa.Column("price", sa.Numeric(20, 6), nullable=False),
        sa.Column(
            "price_includes_tax",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("tax_category", sa.String(80), nullable=False),
        sa.Column("discount", sa.Numeric(20, 6), nullable=True),
        *_common(),
        *_key(_LINES),
        sa.UniqueConstraint(
            "tenant_id", "draft_id", "line_number", name=f"uq_{_LINES}_line"
        ),
        sa.CheckConstraint(
            "what_for IN ('service', 'installation', 'equipment', 'other')",
            name=f"ck_{_LINES}_what_for",
        ),
        sa.CheckConstraint("quantity >= 0", name=f"ck_{_LINES}_quantity"),
        sa.CheckConstraint("price >= 0", name=f"ck_{_LINES}_price"),
        sa.CheckConstraint("discount >= 0", name=f"ck_{_LINES}_discount"),
        _within(_LINES, "draft_id", _DRAFTS),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_LINES}_draft_id", _LINES, ["tenant_id", "draft_id"], schema=_SCHEMA
    )
    _rows(_DRAFTS)
    _rows(_LINES)
    op.execute(f"""
        CREATE FUNCTION {_SCHEMA}.refuse_issued_draft() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.status = 'issued' THEN
            RAISE EXCEPTION 'an issued draft does not change';
          END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER {_DRAFTS}_fixed BEFORE UPDATE OR DELETE
          ON {_SCHEMA}.{_DRAFTS}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.refuse_issued_draft();
        CREATE FUNCTION {_SCHEMA}.refuse_issued_draft_line() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          of_draft uuid;
          of_tenant uuid;
        BEGIN
          IF TG_OP = 'INSERT' THEN
            of_draft := NEW.draft_id; of_tenant := NEW.tenant_id;
          ELSE
            of_draft := OLD.draft_id; of_tenant := OLD.tenant_id;
          END IF;
          IF EXISTS (
            SELECT 1 FROM {_SCHEMA}.{_DRAFTS} d
            WHERE d.tenant_id = of_tenant AND d.status = 'issued'
              AND (d.id = of_draft OR (TG_OP = 'UPDATE' AND d.id = NEW.draft_id))
          ) THEN
            RAISE EXCEPTION 'the lines of an issued draft do not change';
          END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER {_LINES}_fixed BEFORE INSERT OR UPDATE OR DELETE
          ON {_SCHEMA}.{_LINES}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.refuse_issued_draft_line();
        REVOKE ALL ON FUNCTION {_SCHEMA}.refuse_issued_draft() FROM PUBLIC;
        REVOKE ALL ON FUNCTION {_SCHEMA}.refuse_issued_draft_line() FROM PUBLIC;
    """)  # noqa: S608  # nosec B608 -- closed identifiers only


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.drop_table(_LINES, schema=_SCHEMA)
    op.drop_table(_DRAFTS, schema=_SCHEMA)
    op.execute(f"DROP FUNCTION {_SCHEMA}.refuse_issued_draft_line()")
    op.execute(f"DROP FUNCTION {_SCHEMA}.refuse_issued_draft()")
