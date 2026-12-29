"""A customer's own tax treatment, with its proof, from a day to a day.

Revision ID: tx_0013_treatments
Revises: tx_0012_charged_boxes

One table under forced row-level security. A trigger refuses two treatments of
one customer for one day, also when two are saved at once. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0013_treatments"
down_revision = "tx_0012_charged_boxes"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_TABLE = "customer_tax_treatments"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("customer_id", sa.Uuid()),
        sa.Column("customer_name", sa.String(200)),
        sa.Column("position_id", sa.Uuid(), nullable=False),
        sa.Column("proof", sa.String(200), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("proof_files", sa.Integer()),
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
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [
                f"{_SCHEMA}.fiscal_positions.tenant_id",
                f"{_SCHEMA}.fiscal_positions.id",
            ],
            name="fk_customer_tax_treatments_position",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "ends_on >= starts_on", name="ck_customer_tax_treatments_dates"
        ),
        sa.CheckConstraint(
            "proof_files IS NULL OR proof_files >= 0",
            name="ck_customer_tax_treatments_proof_files",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_customer_tax_treatments_of_customer",
        _TABLE,
        ["tenant_id", "customer_id", "starts_on"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_tax.customer_tax_treatments ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.customer_tax_treatments FORCE ROW LEVEL SECURITY;
        CREATE POLICY customer_tax_treatments_tenant_isolation
            ON mod_tax.customer_tax_treatments
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE
            ON mod_tax.customer_tax_treatments TO app_user;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_tax.one_treatment_a_day() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(
                hashtextextended(NEW.tenant_id::text || NEW.customer_id::text, 0)
            );
            IF EXISTS (
                SELECT 1 FROM mod_tax.customer_tax_treatments t
                WHERE t.tenant_id = NEW.tenant_id
                  AND t.customer_id = NEW.customer_id
                  AND t.id <> NEW.id
                  AND t.starts_on <= NEW.ends_on
                  AND t.ends_on >= NEW.starts_on
            ) THEN
                RAISE EXCEPTION 'two tax treatments of one customer for one day'
                    USING ERRCODE = 'exclusion_violation';
            END IF;
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER customer_tax_treatments_one_a_day
            BEFORE INSERT OR UPDATE ON mod_tax.customer_tax_treatments
            FOR EACH ROW EXECUTE FUNCTION mod_tax.one_treatment_a_day();
        """
    )


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.execute("DROP FUNCTION mod_tax.one_treatment_a_day()")
