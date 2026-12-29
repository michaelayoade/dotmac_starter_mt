"""Staff fill in how somebody heard of us, where nobody could be asked.

Revision ID: sa_0030_heard_filled
Revises: sa_0029_public_source
"""

from __future__ import annotations

from alembic import op

revision = "sa_0030_heard_filled"
down_revision = "sa_0029_public_source"
branch_labels = None
depends_on = None

_COLUMNS = "heard_source_id, heard_campaign_id"


def upgrade() -> None:
    op.execute(f"GRANT UPDATE ({_COLUMNS}) ON mod_sales.lead_enquiries TO app_user")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE ({_COLUMNS}) ON mod_sales.lead_enquiries FROM app_user")
