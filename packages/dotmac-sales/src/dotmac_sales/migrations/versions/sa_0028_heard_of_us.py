"""What somebody said about how they heard of us, on the enquiry. Added
columns, written only when the enquiry is kept.

Revision ID: sa_0028_heard_of_us
Revises: sa_0027_yes_waiting
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0028_heard_of_us"
down_revision = "sa_0027_yes_waiting"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = "lead_enquiries"


def upgrade() -> None:
    for name, type_ in (
        ("heard_source_id", sa.Uuid()),
        ("heard_campaign_id", sa.Uuid()),
        ("referral_code", sa.String(40)),
    ):
        op.add_column(_TABLE, sa.Column(name, type_), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_sales_lead_enquiries_heard",
        _TABLE,
        "lead_sources",
        ["tenant_id", "heard_source_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_sales_lead_enquiries_heard",
        _TABLE,
        ["tenant_id", "heard_source_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_sales_lead_enquiries_heard", _TABLE, schema=_SCHEMA)
    op.drop_constraint(
        "fk_sales_lead_enquiries_heard", _TABLE, schema=_SCHEMA, type_="foreignkey"
    )
    for name in ("referral_code", "heard_campaign_id", "heard_source_id"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
