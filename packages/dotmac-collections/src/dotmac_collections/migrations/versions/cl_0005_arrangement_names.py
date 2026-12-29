"""Arrangements are collections' own: their two rights and three settings
keep every grant and value under the new names.

Revision ID: cl_0005_arrangement_names
Revises: cl_0004_chasing
"""

from __future__ import annotations

from dotmac_kernel.migrations.renamed_rights import carry_rights, carry_settings
from dotmac_kernel.migrations.row_security import require_every_organisation

revision = "cl_0005_arrangement_names"
down_revision = "cl_0004_chasing"
branch_labels = None
depends_on = None

RENAMES = {
    "money_flows.arrangement.agree": "collections.arrangement.agree_parts",
    "money_flows.arrangement.end": "collections.arrangement.end_parts",
}
_KEYS = (
    "arrangement_grace_days",
    "arrangement_on_missed",
    "arrangement_pauses_warnings",
)


def upgrade() -> None:
    require_every_organisation("cl_0005")
    carry_rights(RENAMES)
    carry_settings(_KEYS, old="money_flows", new="collections")


def downgrade() -> None:
    require_every_organisation("cl_0005")
    carry_rights(RENAMES, back=True)
    carry_settings(_KEYS, old="collections", new="money_flows")
