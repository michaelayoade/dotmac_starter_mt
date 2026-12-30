"""The source a customer came by; who accepted a version of the terms.

Revision ID: cu_0009_came_by_accepted_by
Revises: cu_0008_portal_roles
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0009_came_by_accepted_by"
down_revision = "cu_0008_portal_roles"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_ADDED = (
    ("customer_accounts", "came_by", 80),
    ("customer_legal_acceptances", "accepted_by", 200),
    ("customer_legal_acceptances", "accepted_how", 40),
)


def upgrade() -> None:
    for table, name, length in _ADDED:
        op.add_column(table, sa.Column(name, sa.String(length)), schema=_SCHEMA)


def downgrade() -> None:
    for table, name, _ in reversed(_ADDED):
        op.drop_column(table, name, schema=_SCHEMA)
