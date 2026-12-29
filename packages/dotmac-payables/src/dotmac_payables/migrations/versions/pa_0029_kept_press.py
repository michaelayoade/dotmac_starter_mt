"""The kept press is finished by a job: its tries, the next one, and why not.
And how many paid lines "Finance is gone" left billed there (D-1155; added to
this step before it joined). And what became of the kept press, for the list
(D-1199, added the same way).

Revision ID: pa_0029_kept_press
Revises: pa_0028_contractor_received
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "pa_0029_kept_press"
down_revision: str | None = "pa_0028_contractor_received"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

_S = "mod_payables"


def upgrade() -> None:
    for column in (
        sa.Column("press_tries", sa.Integer()),
        sa.Column("press_after", sa.DateTime(timezone=True)),
        sa.Column("press_failed", sa.String(500)),
        sa.Column("after_release", sa.String(23)),
    ):
        op.add_column("contractor_work", column, schema=_S)
    op.create_check_constraint(
        "ck_contractor_work_after_release",
        "contractor_work",
        "after_release IN ('released_being_finished', 'not_finished')",
        schema=_S,
    )
    op.add_column("contractor_money", sa.Column("left_paid", sa.Integer()), schema=_S)


def downgrade() -> None:
    op.drop_column("contractor_money", "left_paid", schema=_S)
    op.drop_constraint("ck_contractor_work_after_release", "contractor_work", schema=_S)
    for name in ("after_release", "press_failed", "press_after", "press_tries"):
        op.drop_column("contractor_work", name, schema=_S)
