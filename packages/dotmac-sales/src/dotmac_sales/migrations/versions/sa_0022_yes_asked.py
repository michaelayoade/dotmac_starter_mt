"""The addresses a link to confirm a yes was sent to, and when. Added columns;
nothing sent before is counted.

Revision ID: sa_0022_yes_asked
Revises: sa_0021_pay_link_unsent
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0022_yes_asked"
down_revision = "sa_0021_pay_link_unsent"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = "lead_enquiries"


def upgrade() -> None:
    for name, type_ in (
        ("yes_asked_email", sa.String(320)),
        ("yes_asked_phone", sa.String(60)),
        ("yes_asked_at", sa.DateTime(timezone=True)),
    ):
        op.add_column(_TABLE, sa.Column(name, type_), schema=_SCHEMA)
    op.create_index(
        "ix_sales_lead_enquiries_asked",
        _TABLE,
        ["tenant_id", "yes_asked_at"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_sales_lead_enquiries_asked", _TABLE, schema=_SCHEMA)
    for name in ("yes_asked_at", "yes_asked_phone", "yes_asked_email"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
