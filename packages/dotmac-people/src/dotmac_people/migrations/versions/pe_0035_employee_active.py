"""pe_0035_employee_active: a staff record starts active (D-1459).

Revision ID: pe_0035_employee_active
Revises: pe_0034_standing
"""

from __future__ import annotations

from alembic import op

revision = "pe_0035_employee_active"
down_revision = "pe_0034_standing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("employees", "status", server_default="ACTIVE", schema="mod_people")


def downgrade() -> None:
    op.alter_column("employees", "status", server_default="DRAFT", schema="mod_people")
