"""The customer who asked from their portal and the area they chose, kept on the
enquiry. Added columns; nothing kept before is changed.

Revision ID: sa_0031_portal_enquiry
Revises: sa_0030_heard_filled
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0031_portal_enquiry"
down_revision = "sa_0030_heard_filled"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = "lead_enquiries"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("customer_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("area_said", sa.String(500)), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_sales_lead_enquiries_customer",
        _TABLE,
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_sales_lead_enquiries_customer",
        _TABLE,
        ["tenant_id", "customer_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_sales_lead_enquiries_customer", _TABLE, schema=_SCHEMA)
    op.drop_constraint(
        "fk_sales_lead_enquiries_customer",
        _TABLE,
        schema=_SCHEMA,
        type_="foreignkey",
    )
    for name in ("area_said", "customer_id"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
