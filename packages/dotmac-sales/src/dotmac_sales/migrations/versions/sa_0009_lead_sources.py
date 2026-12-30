"""The organisation's lead sources; a lead's source and the reseller who
brought it.

Revision ID: sa_0009_lead_sources
Revises: sa_0008_lead_follow_up
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0009_lead_sources"
down_revision = "sa_0008_lead_follow_up"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.create_table(
        "lead_sources",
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
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_lead_sources_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_lead_sources_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_lead_sources_name"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.lead_sources"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY lead_sources_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")
    op.add_column("leads", sa.Column("source_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column("leads", sa.Column("brought_by_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_leads_source_id",
        "leads",
        "lead_sources",
        ["tenant_id", "source_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    # An order accepted before anybody said who the customer is gets it once,
    # from staff; the trigger keeps a customer, once said, from ever changing.
    op.execute(
        f"CREATE FUNCTION {_SCHEMA}.refuse_order_customer_change() "
        "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF OLD.customer_ref IS NOT NULL "
        "AND NEW.customer_ref IS DISTINCT FROM OLD.customer_ref THEN "
        "RAISE EXCEPTION 'an order keeps its customer'; "
        "END IF; RETURN NEW; END $$"
    )
    op.execute(
        "CREATE TRIGGER sales_orders_keep_customer BEFORE UPDATE ON "
        f"{_SCHEMA}.sales_orders FOR EACH ROW EXECUTE FUNCTION "
        f"{_SCHEMA}.refuse_order_customer_change()"
    )
    op.execute(f"GRANT UPDATE (customer_ref) ON {_SCHEMA}.sales_orders TO app_user")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE (customer_ref) ON {_SCHEMA}.sales_orders FROM app_user")
    op.execute(f"DROP TRIGGER sales_orders_keep_customer ON {_SCHEMA}.sales_orders")
    op.execute(f"DROP FUNCTION {_SCHEMA}.refuse_order_customer_change()")
    op.drop_constraint("fk_leads_source_id", "leads", schema=_SCHEMA)
    op.drop_column("leads", "brought_by_id", schema=_SCHEMA)
    op.drop_column("leads", "source_id", schema=_SCHEMA)
    op.drop_table("lead_sources", schema=_SCHEMA)
