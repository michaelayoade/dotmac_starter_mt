"""Referral statuses as they are named, the reason at reject, and the reward.

Revision ID: rf_0003_statuses_and_reason
Revises: rf_0002_service_location_ref
"""

import sqlalchemy as sa

from alembic import op

revision = "rf_0003_statuses_and_reason"
down_revision = "rf_0002_service_location_ref"
branch_labels = None
depends_on = None

_SCHEMA = "mod_referrals"
_COLUMNS = (
    ("source", sa.String(80), None),
    ("notes", sa.Text(), None),
    ("qualified_at", sa.DateTime(timezone=True), None),
    ("reject_reason", sa.String(500), None),
    ("reward_state", sa.String(24), "none"),
    ("reward_amount", sa.Numeric(20, 6), None),
    ("reward_currency", sa.String(3), None),
)


def _renamed(check: str, pairs: tuple[tuple[str, str], ...], start: str) -> None:
    op.drop_constraint("ck_referrals_status", "referrals", schema=_SCHEMA)
    # the rename runs without a company set
    op.execute("ALTER TABLE mod_referrals.referrals NO FORCE ROW LEVEL SECURITY;")
    for old, new in pairs:
        op.execute(
            f"UPDATE mod_referrals.referrals SET status = '{new}' "  # noqa: S608
            f"WHERE status = '{old}';"
        )
    op.execute("ALTER TABLE mod_referrals.referrals FORCE ROW LEVEL SECURITY;")
    op.alter_column("referrals", "status", server_default=start, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_referrals_status", "referrals", check, schema=_SCHEMA
    )


def upgrade() -> None:
    for name, kind, start in _COLUMNS:
        op.add_column(
            "referrals",
            sa.Column(name, kind, nullable=start is None, server_default=start),
            schema=_SCHEMA,
        )
    _renamed(
        "status IN ('waiting', 'qualified', 'rewarded', 'rejected', 'expired')",
        (("attributed", "waiting"), ("converted", "qualified")),
        "waiting",
    )


def downgrade() -> None:
    _renamed(
        "status IN ('attributed', 'converted', 'rejected', 'expired')",
        (
            ("waiting", "attributed"),
            ("qualified", "converted"),
            ("rewarded", "converted"),
        ),
        "attributed",
    )
    for name, _, _ in reversed(_COLUMNS):
        op.drop_column("referrals", name, schema=_SCHEMA)
