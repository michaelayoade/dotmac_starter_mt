"""sv_0003_record_removal: ratings asked about a record go when it is removed.

Revision ID: sv_0003_record_removal
Revises: sv_0002_ratings
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    declare_subject_rows,
    withdraw_subject_rows,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sv_0003_record_removal"
down_revision = "sv_0002_ratings"
branch_labels = None

_SCHEMA = "mod_surveys"
REQUIRES = ("record_removal.v1",)

depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    declare_subject_rows(
        "survey_responses",
        schema=_SCHEMA,
        column="invitation_id",
        step=1,
        via=("survey_invitations", "subject_id"),
    )
    declare_subject_rows(
        "survey_invitations", schema=_SCHEMA, column="subject_id", step=2
    )


def downgrade() -> None:
    withdraw_subject_rows(schema=_SCHEMA)
