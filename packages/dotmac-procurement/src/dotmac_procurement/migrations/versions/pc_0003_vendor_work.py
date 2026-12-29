"""Work asked of vendors: project and vendor on requests, quotes and orders.

Additive.

Revision ID: pc_0003_vendor_work
Revises: pc_0002_goods_receipts
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0003_vendor_work"
down_revision = "pc_0002_goods_receipts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"
_PROJECT = ("sourcing_events", "purchase_orders")
_VENDOR = ("sourcing_invitations", "bid_submissions")
_NAMED = (
    ("sourcing_invitations", "request_number", 100),
    ("sourcing_invitations", "request_title", 240),
    ("bid_submissions", "request_title", 240),
    ("goods_receipts", "order_number", 100),
)
_KEYS = (
    ("bid_submissions", "event_id", "sourcing_events"),
    ("bid_lines", "bid_id", "bid_submissions"),
    ("bid_lines", "sourcing_line_id", "sourcing_event_lines"),
)


def _people() -> None:
    op.execute(
        """
        CREATE TABLE mod_procurement.vendor_people (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            person_id uuid NOT NULL,
            supplier_id uuid NOT NULL,
            may_quote boolean NOT NULL DEFAULT true,
            may_bill boolean NOT NULL DEFAULT false,
            portal boolean NOT NULL DEFAULT false,
            status varchar(24) NOT NULL,
            ended_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_vendor_people_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_vendor_people UNIQUE (tenant_id, person_id, supplier_id),
            CONSTRAINT ck_vendor_people_status
                CHECK (status IN ('active', 'ended')),
            CONSTRAINT fk_vendor_people_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_vendor_people_person_id FOREIGN KEY (tenant_id, person_id)
                REFERENCES public.parties (tenant_id, id),
            CONSTRAINT fk_vendor_people_supplier_id
                FOREIGN KEY (tenant_id, supplier_id)
                REFERENCES public.parties (tenant_id, id)
        );
        """
    )
    name = f"{_SCHEMA}.vendor_people"
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY vendor_people_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO app_user")


def _quote_statuses(more: str) -> None:
    op.drop_constraint(
        "procurement_bid_status", "bid_submissions", schema=_SCHEMA, type_="check"
    )
    op.create_check_constraint(
        "procurement_bid_status",
        "bid_submissions",
        f"status IN ({more}'draft', 'submitted', 'under_evaluation', "
        "'selected', 'rejected')",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    _people()
    op.add_column(
        "sourcing_events",
        sa.Column(
            "amounts_sealed", sa.Boolean(), nullable=False, server_default="true"
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "sourcing_invitations",
        sa.Column("status", sa.String(24), nullable=False, server_default="planned"),
        schema=_SCHEMA,
    )
    for table, column, size in _NAMED:
        op.add_column(table, sa.Column(column, sa.String(size)), schema=_SCHEMA)
    op.execute(
        "UPDATE mod_procurement.sourcing_invitations AS i "
        "SET request_number = e.event_number, request_title = e.title "
        "FROM mod_procurement.sourcing_events AS e "
        "WHERE e.tenant_id = i.tenant_id AND e.id = i.event_id"
    )
    op.execute(
        "UPDATE mod_procurement.bid_submissions AS b SET request_title = e.title "
        "FROM mod_procurement.sourcing_events AS e "
        "WHERE e.tenant_id = b.tenant_id AND e.id = b.event_id"
    )
    op.execute(
        "UPDATE mod_procurement.goods_receipts AS g "
        "SET order_number = o.order_number "
        "FROM mod_procurement.purchase_orders AS o "
        "WHERE o.tenant_id = g.tenant_id AND o.id = g.purchase_order"
    )
    op.add_column("bid_submissions", sa.Column("typed_by", sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        "bid_submissions",
        sa.Column("withdrawn_reason", sa.String(1000)),
        schema=_SCHEMA,
    )
    _quote_statuses("'withdrawn', ")
    op.create_check_constraint(
        "procurement_invitation_status",
        "sourcing_invitations",
        "status IN ('planned', 'asked', 'withdrawn')",
        schema=_SCHEMA,
    )
    # those already sent out were asked
    op.execute(
        "UPDATE mod_procurement.sourcing_invitations AS i SET status = 'asked' "
        "FROM mod_procurement.sourcing_events AS e "
        "WHERE e.tenant_id = i.tenant_id AND e.id = i.event_id "
        "AND e.status <> 'draft'"
    )
    for table in _PROJECT:
        op.add_column(table, sa.Column("project_id", sa.Uuid()), schema=_SCHEMA)
        op.add_column(table, sa.Column("project_name", sa.String(200)), schema=_SCHEMA)
    for table in _VENDOR:
        op.add_column(table, sa.Column("supplier_party_id", sa.Uuid()), schema=_SCHEMA)
        op.create_foreign_key(
            f"fk_{table}_supplier_party",
            table,
            "parties",
            ["tenant_id", "supplier_party_id"],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema="public",
            ondelete="RESTRICT",
        )
    for table, column, target in _KEYS:
        op.create_foreign_key(
            f"fk_{table}_{column}",
            table,
            target,
            ["tenant_id", column],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
        )


def downgrade() -> None:
    held = op.get_bind().exec_driver_sql(
        f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.vendor_people)"  # noqa: S608
    )
    if held.scalar():
        raise RuntimeError("refusing to downgrade: vendor_people still holds rows")
    op.drop_table("vendor_people", schema=_SCHEMA)
    _quote_statuses("")  # refused by the database while a quote is withdrawn
    op.drop_column("bid_submissions", "withdrawn_reason", schema=_SCHEMA)
    op.drop_column("bid_submissions", "typed_by", schema=_SCHEMA)
    op.drop_column("sourcing_events", "amounts_sealed", schema=_SCHEMA)
    for table, column, _ in _NAMED:
        op.drop_column(table, column, schema=_SCHEMA)
    op.drop_column("sourcing_invitations", "status", schema=_SCHEMA)
    for table, column, _ in _KEYS:
        op.drop_constraint(f"fk_{table}_{column}", table, schema=_SCHEMA)
    for table in _VENDOR:
        op.drop_constraint(f"fk_{table}_supplier_party", table, schema=_SCHEMA)
        op.drop_column(table, "supplier_party_id", schema=_SCHEMA)
    for table in _PROJECT:
        op.drop_column(table, "project_name", schema=_SCHEMA)
        op.drop_column(table, "project_id", schema=_SCHEMA)
