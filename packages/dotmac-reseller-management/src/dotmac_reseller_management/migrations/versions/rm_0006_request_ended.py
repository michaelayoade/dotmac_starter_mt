"""rm_0006_request_ended: the database takes "ended" for a request (D-1931).

Only widens the check; no row is rewritten. Downgrade is refused by the check
itself while an ended row exists, and nothing is changed then.

Revision ID: rm_0006_request_ended
Revises: rm_0005_role_rights
"""

from __future__ import annotations

from alembic import op

revision = "rm_0006_request_ended"
down_revision = "rm_0005_role_rights"
branch_labels = None
depends_on = None

_S = "mod_reseller"
_T = "reseller_requests"
_NAME = "ck_reseller_requests_status"
_BEFORE = "'new', 'reviewing', 'scheduled', 'completed', 'rejected'"


def _statuses(said: str) -> None:
    op.drop_constraint(_NAME, _T, schema=_S, type_="check")
    op.create_check_constraint(_NAME, _T, f"status IN ({said})", schema=_S)


def upgrade() -> None:
    _statuses(f"{_BEFORE}, 'ended'")


def downgrade() -> None:
    _statuses(_BEFORE)
