"""An index for the reports that belong to no session (D-1616).

The table holds every accounting report, and the list and the line in App health
ask only for those without a session. It changes no row.

Revision ID: nac_0008_reports_of_no_session
Revises: nac_0007_refused_sign_ins
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0008_reports_of_no_session"
down_revision = "nac_0007_refused_sign_ins"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netaccess"
_WHERE = "session_id IS NULL AND connection_ref IS NOT NULL"


def upgrade() -> None:
    op.create_index(
        "ix_netaccess_accounting_unmatched",
        "accounting_observations",
        ["tenant_id", "observed_at"],
        schema=_SCHEMA,
        postgresql_where=sa.text(_WHERE),
        sqlite_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_netaccess_accounting_unmatched",
        "accounting_observations",
        schema=_SCHEMA,
    )
