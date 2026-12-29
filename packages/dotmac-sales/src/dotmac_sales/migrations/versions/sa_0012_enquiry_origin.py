"""Where an enquiry came from: campaign, advert and page. Added columns.

Revision ID: sa_0012_enquiry_origin
Revises: sa_0011_served_told
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0012_enquiry_origin"
down_revision = "sa_0011_served_told"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def _columns() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("campaign_code", sa.String(80)),
        sa.Column("campaign_id", sa.Uuid()),
        sa.Column("advert_ref", sa.String(240)),
        sa.Column("page_ref", sa.String(500)),
    )


def upgrade() -> None:
    for column in _columns():
        op.add_column("lead_enquiries", column, schema=_SCHEMA)
    op.create_index(
        "ix_sales_lead_enquiries_campaign",
        "lead_enquiries",
        ["tenant_id", "campaign_id", "received_at"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_sales_lead_enquiries_campaign", "lead_enquiries", schema=_SCHEMA)
    for column in reversed(_columns()):
        op.drop_column("lead_enquiries", column.name, schema=_SCHEMA)
