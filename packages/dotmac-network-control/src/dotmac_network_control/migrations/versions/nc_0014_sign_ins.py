"""Where customers sign in: said per router, and what the server accepts.

Revision ID: nc_0014_sign_ins
Revises: nc_0013_message_page
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0014_sign_ins"
down_revision = "nc_0013_message_page"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def _columns() -> tuple[tuple[str, sa.Column], ...]:
    at = sa.DateTime(timezone=True)
    return (
        # empty: nobody has said, which counts as yes
        ("device_access", sa.Column("takes_sign_ins", sa.String(16))),
        ("device_access", sa.Column("sign_in_address", sa.String(64))),
        ("device_access", sa.Column("sign_ins_seen_at", at)),
        ("device_access", sa.Column("message_page_list", sa.String(120))),
        (
            "device_access",
            sa.Column(
                "gives_no_ipv6", sa.Boolean(), nullable=False, server_default="false"
            ),
        ),
        ("send_policies", sa.Column("clients", sa.Text())),
        ("send_policies", sa.Column("clients_read_at", at)),
        ("olt_profiles", sa.Column("retired_on", sa.Date())),
        ("device_presets", sa.Column("retired_on", sa.Date())),
    )


def upgrade() -> None:
    for table, column in _columns():
        op.add_column(table, column, schema=_SCHEMA)


def downgrade() -> None:
    for table, column in reversed(_columns()):
        op.drop_column(table, column.name, schema=_SCHEMA)
