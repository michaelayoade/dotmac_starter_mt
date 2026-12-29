"""A post may be of no plan and may belong to a campaign.

Revision ID: ct_0002_posts
Revises: ct_0001_content
"""

import sqlalchemy as sa

from alembic import op

revision = "ct_0002_posts"
down_revision = "ct_0001_content"
branch_labels = None
depends_on = None

_SCHEMA = "mod_content"


def upgrade() -> None:
    op.alter_column("content_items", "content_plan_id", nullable=True, schema=_SCHEMA)
    op.add_column("content_items", sa.Column("campaign_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        "content_items", sa.Column("campaign_name", sa.String(200)), schema=_SCHEMA
    )
    op.create_index(
        "ix_content_items_tenant_campaign",
        "content_items",
        ["tenant_id", "campaign_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    # posts of no plan can't go back under the old rule: this stops on them
    op.drop_index("ix_content_items_tenant_campaign", "content_items", schema=_SCHEMA)
    op.drop_column("content_items", "campaign_name", schema=_SCHEMA)
    op.drop_column("content_items", "campaign_id", schema=_SCHEMA)
    op.alter_column("content_items", "content_plan_id", nullable=False, schema=_SCHEMA)
