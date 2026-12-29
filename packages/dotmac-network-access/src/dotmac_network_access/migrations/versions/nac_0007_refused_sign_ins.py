"""An index for the list of refused sign-ins.

It changes no row: names kept by earlier versions stay, and no page shows them.

Revision ID: nac_0007_refused_sign_ins
Revises: nac_0006_nas_retired
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0007_refused_sign_ins"
down_revision = "nac_0006_nas_retired"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netaccess"


def upgrade() -> None:
    op.create_index(
        "ix_netaccess_auth_refused",
        "authentication_observations",
        ["tenant_id", "observed_at"],
        schema=_SCHEMA,
        postgresql_where=sa.text("outcome = 'rejected'"),
        sqlite_where=sa.text("outcome = 'rejected'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_netaccess_auth_refused", "authentication_observations", schema=_SCHEMA
    )
