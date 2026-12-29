"""What is to be booked, for an application without accounting.

One new table, the company's own rows under forced row security. Nothing is
deleted: an order is ended.

Revision ID: 0059_booking_orders
Revises: 0058_message_secret
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0059_booking_orders"
down_revision = "0058_message_secret"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "booking_orders",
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
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(80), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("entry", sa.JSON(), nullable=False),
        sa.Column("actor_ref", sa.String(255), nullable=False),
        sa.Column("ended_on", sa.Date()),
        sa.Column("ended_reason", sa.Text()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_booking_orders_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "kind",
            "document_id",
            name="uq_booking_orders_document",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute("ALTER TABLE public.booking_orders ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.booking_orders FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY booking_orders_tenant_isolation ON public.booking_orders "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.booking_orders TO app_user")
    _sent_marks()


def _sent_marks() -> None:
    op.create_table(
        "booking_orders_sent",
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
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("part", sa.String(4), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_booking_orders_sent_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "owner",
            "order_id",
            "part",
            name="uq_booking_orders_sent_order",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute("ALTER TABLE public.booking_orders_sent ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.booking_orders_sent FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY booking_orders_sent_tenant_isolation "
        "ON public.booking_orders_sent "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT ON public.booking_orders_sent TO app_user")


def downgrade() -> None:
    op.drop_table("booking_orders_sent")
    op.drop_table("booking_orders")
