"""Add recipient-scoped stop evidence.

Revision ID: ca_0003_recipient_stop
Revises: ca_0002_delivery_deadline
Create Date: 2026-12-10
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0003_recipient_stop"
down_revision = "ca_0002_delivery_deadline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "campaign_recipient_stops",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("source_owner", sa.String(120), nullable=False),
        sa.Column("source_event_id", sa.String(255), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "recipient_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "recipient_id"],
            [
                "mod_campaigns.campaign_recipients.tenant_id",
                "mod_campaigns.campaign_recipients.id",
            ],
            name="fk_campaign_recipient_stops_recipient",
            ondelete="CASCADE",
        ),
        schema="mod_campaigns",
    )
    op.execute(
        "ALTER TABLE mod_campaigns.campaign_recipient_stops ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE mod_campaigns.campaign_recipient_stops FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "CREATE POLICY campaign_recipient_stops_tenant_isolation "
        "ON mod_campaigns.campaign_recipient_stops "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "REVOKE UPDATE, DELETE, TRUNCATE ON mod_campaigns.campaign_recipient_stops "
        "FROM app_user"
    )
    op.execute(
        "GRANT SELECT, INSERT ON mod_campaigns.campaign_recipient_stops TO app_user"
    )


def downgrade() -> None:
    raise NotImplementedError("Removing stop evidence can reopen delivery admission")
