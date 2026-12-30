"""What the customer reads about an outage, beside what staff wrote about it.

Additive. The downgrade drops the words only.

Revision ID: se_0003_outage_words
Revises: se_0002_services_and_causes
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0003_outage_words"
down_revision = "se_0002_services_and_causes"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"


def upgrade() -> None:
    op.add_column(
        "service_outages",
        sa.Column("said", sa.String(240), nullable=False, server_default=""),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("service_outages", "said", schema=_SCHEMA)
