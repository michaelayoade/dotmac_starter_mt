"""One order line can be cancelled; an enquiry may name its conversation; a
quote keeps when the customer first saw it.

Revision ID: sa_0005_line_cancel
Revises: sa_0004_lead_enquiries
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0005_line_cancel"
down_revision = "sa_0004_lead_enquiries"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "sales_order_lines",
        sa.Column("status", sa.String(30), nullable=False, server_default="open"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sales_order_lines_status",
        "sales_order_lines",
        "status IN ('open', 'cancelled')",
        schema=_SCHEMA,
    )
    op.execute(
        "GRANT UPDATE (status, updated_at) ON mod_sales.sales_order_lines TO app_user"
    )
    op.add_column(
        "lead_enquiries",
        sa.Column("conversation_ref", sa.String(36), nullable=True),
        schema=_SCHEMA,
    )

    op.add_column(
        "quotes",
        sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("quotes", "viewed_at", schema=_SCHEMA)
    op.drop_column("lead_enquiries", "conversation_ref", schema=_SCHEMA)
    op.drop_column("sales_order_lines", "status", schema=_SCHEMA)
