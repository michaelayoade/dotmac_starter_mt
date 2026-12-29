"""The day each posting is booked on is kept with it (tenant plane).

``posting_consequences.booking_day`` is written with the row, so an order sent
to accounting later carries the day of its command. Added empty: an existing row
is booked, as it would be today, on the company's day of its posting. No row or
amount changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0026_booking_day"
down_revision = "bi_0025_paid_time"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "posting_consequences"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(
        _TABLE, sa.Column("booking_day", sa.Date(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_column(_TABLE, "booking_day", schema=_SCHEMA)
