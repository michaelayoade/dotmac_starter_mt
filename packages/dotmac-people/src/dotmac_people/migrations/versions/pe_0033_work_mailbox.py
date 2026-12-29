"""The work mailbox asked for one staff member.

Revision ID: pe_0033_work_mailbox
Revises: pe_0032_grievances
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "pe_0033_work_mailbox"
down_revision = "pe_0032_grievances"
branch_labels = None
depends_on = None

_S = "mod_people"
_T = "work_mailboxes"


def _text(name: str, length: int, needed: bool = True) -> Any:
    if not needed:
        return sa.Column(name, sa.String(length))
    return sa.Column(name, sa.String(length), nullable=False, server_default="")


def _moment(name: str, needed: bool = False) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not needed)


def upgrade() -> None:
    op.create_table(
        _T,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        _text("address", 254, False),
        _text("private_address", 254, False),
        sa.Column("asked_by", sa.Uuid()),
        sa.Column("state", sa.String(12), nullable=False),
        _text("link", 12),
        sa.Column("box_made", sa.Boolean(), nullable=False, server_default=sa.false()),
        _text("operation", 20),
        _text("operation_ref", 40),
        _text("link_ref", 40),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        _text("said", 40),
        _moment("since", True),
        _moment("try_after"),
        _moment("told_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_work_mailboxes_id"),
        sa.UniqueConstraint("tenant_id", "employee_id", name="uq_work_mailbox_person"),
        sa.UniqueConstraint("tenant_id", "address", name="uq_work_mailbox_address"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_work_mailboxes_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            [f"{_S}.employees.tenant_id", f"{_S}.employees.id"],
            name="fk_work_mailboxes_employee",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "state IN ('asked', 'made', 'choose', 'closing', 'closed', 'not_closed')",
            name="ck_work_mailboxes_state",
        ),
        schema=_S,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_S}.{_T} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_S}.{_T} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_T}_tenant_isolation ON {_S}.{_T} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    # never removed: an address once ours stays taken
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_S}.{_T} TO app_user")


def downgrade() -> None:
    op.drop_table(_T, schema=_S)
