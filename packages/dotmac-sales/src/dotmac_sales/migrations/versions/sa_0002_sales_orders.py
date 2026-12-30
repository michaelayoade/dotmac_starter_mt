"""A sales order per accepted quote, with its lines."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sa_0002_sales_orders"
down_revision = "sa_0001_sales"
branch_labels = None
_NEEDS = ("customer_catalog.v1", "places.v1")
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(("customer_catalog.v1",))

_SCHEMA = "mod_sales"


def _common(table: str) -> tuple[sa.Column[object] | sa.Constraint, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_sales_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    )


def _money(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Numeric(18, 2), nullable=False)


_LEAD_COLUMNS = (
    ("party_id", sa.Uuid()),
    ("owner_id", sa.Uuid()),
    ("source", sa.String(80)),
    ("reason_lost", sa.String(500)),
    ("area_id", sa.Uuid()),
    ("installation_place", sa.String(500)),
)


def _quote_columns() -> tuple[sa.Column[object], ...]:
    def yes_no(name: str) -> sa.Column[object]:
        return sa.Column(name, sa.Boolean(), server_default=sa.false(), nullable=False)

    return (
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("place_id", sa.Uuid(), nullable=True),
        sa.Column("provisional_reason", sa.String(200), nullable=True),
        sa.Column("how_agreed", sa.String(16), nullable=True),
        sa.Column("agreed_on", sa.Date(), nullable=True),
        yes_no("tax_by_hand"),
        yes_no("price_provisional"),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), _NEEDS)
    # a quote for an existing customer needs no lead
    op.alter_column("quotes", "lead_id", nullable=True, schema=_SCHEMA)
    op.add_column(
        "quotes", sa.Column("customer_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_sales_quotes_customer",
        "quotes",
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_sales_quotes_for_whom",
        "quotes",
        "lead_id IS NOT NULL OR customer_id IS NOT NULL",
        schema=_SCHEMA,
    )
    for column in _quote_columns():
        op.add_column("quotes", column, schema=_SCHEMA)
    op.add_column(
        "quote_lines",
        sa.Column("line_kind", sa.String(20), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_sales_quotes_owner_id",
        "quotes",
        "parties",
        ["tenant_id", "owner_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_sales_quotes_place",
        "quotes",
        "places",
        ["tenant_id", "place_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    for name, kind in _LEAD_COLUMNS:
        op.add_column("leads", sa.Column(name, kind, nullable=True), schema=_SCHEMA)
    for name in ("pipeline_id", "stage_id", "probability"):
        op.alter_column("leads", name, nullable=True, schema=_SCHEMA)
    op.add_column(
        "quotes", sa.Column("number", sa.String(40), nullable=True), schema=_SCHEMA
    )
    op.create_unique_constraint(
        "uq_sales_quotes_number", "quotes", ["tenant_id", "number"], schema=_SCHEMA
    )
    # a lead for a person or company keeps the link it was made with
    op.execute("ALTER TABLE mod_sales.leads NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        "UPDATE mod_sales.leads SET party_id = subject_opaque_id::uuid "
        "WHERE subject_kind = 'party' AND subject_opaque_id ~ "
        "'^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$';"
    )
    op.execute("ALTER TABLE mod_sales.leads FORCE ROW LEVEL SECURITY;")
    for name in ("party_id", "owner_id"):
        op.create_foreign_key(
            f"fk_sales_leads_{name}",
            "leads",
            "parties",
            ["tenant_id", name],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema="public",
            ondelete="RESTRICT",
        )
    op.create_table(
        "sales_orders",
        *_common("sales_orders"),
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("quote_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("customer_ref", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        _money("subtotal"),
        _money("discount_amount"),
        _money("tax_total"),
        _money("total"),
        sa.UniqueConstraint("tenant_id", "quote_id", name="uq_sales_orders_quote"),
        sa.UniqueConstraint("tenant_id", "number", name="uq_sales_orders_number"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            ["mod_sales.quotes.tenant_id", "mod_sales.quotes.id"],
            ondelete="RESTRICT",
            name="fk_sales_orders_quote",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            ["mod_sales.leads.tenant_id", "mod_sales.leads.id"],
            ondelete="RESTRICT",
            name="fk_sales_orders_lead",
        ),
        sa.CheckConstraint(
            "status IN ('confirmed', 'cancelled')", name="ck_sales_orders_status"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_sales_orders_tenant_customer",
        "sales_orders",
        ["tenant_id", "customer_ref"],
        schema=_SCHEMA,
    )
    op.create_table(
        "sales_order_lines",
        *_common("sales_order_lines"),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 6), nullable=False),
        sa.Column("unit_price", sa.Numeric(18, 6), nullable=False),
        _money("discount_amount"),
        _money("tax_amount"),
        _money("amount"),
        sa.Column("catalogue_ref", sa.String(240), nullable=True),
        sa.Column("line_kind", sa.String(20), nullable=True),
        sa.UniqueConstraint(
            "tenant_id",
            "order_id",
            "position",
            name="uq_sales_order_lines_position",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            ["mod_sales.sales_orders.tenant_id", "mod_sales.sales_orders.id"],
            ondelete="CASCADE",
            name="fk_sales_order_lines_order",
        ),
        schema=_SCHEMA,
    )
    for table in ("sales_orders", "sales_order_lines"):
        op.execute(f"ALTER TABLE mod_sales.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_sales.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_sales.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(
            f"REVOKE ALL PRIVILEGES ON TABLE mod_sales.{table} FROM platform_api;"
        )
    # An order's figures are the accepted quote's: only its status changes, and
    # its lines never do.
    op.execute("GRANT SELECT, INSERT ON mod_sales.sales_orders TO app_user;")
    op.execute(
        "GRANT UPDATE (status, updated_at) ON mod_sales.sales_orders TO app_user;"
    )
    op.execute("GRANT SELECT, INSERT ON mod_sales.sales_order_lines TO app_user;")


def downgrade() -> None:
    # fails, and should, while a quote without a lead exists
    op.alter_column("quotes", "lead_id", nullable=False, schema=_SCHEMA)
    op.drop_constraint("ck_sales_quotes_for_whom", "quotes", schema=_SCHEMA)
    op.drop_constraint("fk_sales_quotes_customer", "quotes", schema=_SCHEMA)
    op.drop_column("quotes", "customer_id", schema=_SCHEMA)
    op.drop_constraint("fk_sales_quotes_place", "quotes", schema=_SCHEMA)
    op.drop_constraint("fk_sales_quotes_owner_id", "quotes", schema=_SCHEMA)
    op.drop_column("quote_lines", "line_kind", schema=_SCHEMA)
    for column in reversed(_quote_columns()):
        op.drop_column("quotes", column.name, schema=_SCHEMA)
    op.drop_table("sales_order_lines", schema=_SCHEMA)
    op.drop_index("ix_sales_orders_tenant_customer", "sales_orders", schema=_SCHEMA)
    op.drop_table("sales_orders", schema=_SCHEMA)
    for name in ("party_id", "owner_id"):
        op.drop_constraint(f"fk_sales_leads_{name}", "leads", schema=_SCHEMA)
    op.drop_constraint("uq_sales_quotes_number", "quotes", schema=_SCHEMA)
    op.drop_column("quotes", "number", schema=_SCHEMA)
    for name, _ in reversed(_LEAD_COLUMNS):
        op.drop_column("leads", name, schema=_SCHEMA)
