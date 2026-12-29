"""Nobody creates objects in schema public because everyone may.

A database born before PostgreSQL 15 keeps CREATE on schema public for everyone
after its upgrade. A login with a written-out list of rights must not have it,
and no grant by name takes it away. The way back gives nothing back: it would
open the road again, and PostgreSQL 15 never had it.

Revision ID: 0049_public_schema_create
Revises: 0048_secret_setting_rows
"""

from __future__ import annotations

from alembic import op

revision = "0049_public_schema_create"
down_revision = "0048_secret_setting_rows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")


def downgrade() -> None:
    pass
