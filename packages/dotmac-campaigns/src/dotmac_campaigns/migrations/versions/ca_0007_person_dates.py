"""Sending on a date of each person, once per person, date and year.

Revision ID: ca_0007_person_dates
Revises: ca_0006_sender
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ca_0007_person_dates"
down_revision = "ca_0006_sender"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"
_SENDS = "mod_campaigns.campaign_date_sends"


def _columns() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("retried_at", sa.DateTime(timezone=True)),
        sa.Column("date_code", sa.String(60)),
        sa.Column("date_days_after", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("date_years", sa.String(80)),
        sa.Column("date_narrow", sa.JSON()),
        sa.Column("date_also", sa.JSON()),
        sa.Column("date_daily_limit", sa.Integer()),
    )


def upgrade() -> None:
    for column in _columns():
        op.add_column("campaigns", column, schema=_SCHEMA)
    op.create_table(
        "campaign_date_sends",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("campaign_id", sa.Uuid(), nullable=False),
        sa.Column("date_code", sa.String(60), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "date_code",
            "party_id",
            "year",
            name="uq_campaign_date_sends_once",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_campaign_date_sends_day",
        "campaign_date_sends",
        ["tenant_id", "campaign_id", "sent_on"],
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SENDS} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_SENDS} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY campaign_date_sends_tenant_isolation ON {_SENDS} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {_SENDS} FROM app_user")
    op.execute(f"GRANT SELECT, INSERT ON {_SENDS} TO app_user")


def downgrade() -> None:
    raise NotImplementedError("Removing what was sent can send it again")
