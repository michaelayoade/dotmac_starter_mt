"""pe_0010_lifted_suspension: a lifted suspension is kept, with day, person and
reason.

Revision ID: pe_0010_lifted_suspension
Revises: pe_0009_payslip_address
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0010_lifted_suspension"
down_revision = "pe_0009_payslip_address"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    for column in (
        sa.Column("lifted_on", sa.Date()),
        sa.Column("lifted_reason", sa.String(400)),
        sa.Column("lifted_by", sa.Uuid()),
        sa.Column(
            "never_held", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    ):
        op.add_column("suspensions", column, schema=_SCHEMA)


def downgrade() -> None:
    for name in ("never_held", "lifted_by", "lifted_reason", "lifted_on"):
        op.drop_column("suspensions", name, schema=_SCHEMA)
