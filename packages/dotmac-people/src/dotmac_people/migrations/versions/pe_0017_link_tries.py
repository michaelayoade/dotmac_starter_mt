"""pe_0017_link_tries: how many wrong tries at somebody's payslip links have
been forgiven, so that only a person opens a shut link again.

Revision ID: pe_0017_link_tries
Revises: pe_0016_date_runs
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0017_link_tries"
down_revision = "pe_0016_date_runs"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    op.add_column(
        "employees",
        sa.Column(
            "payslip_link_forgiven",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("employees", "payslip_link_forgiven", schema=_SCHEMA)
