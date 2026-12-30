"""pe_0018_leave_payouts: leave asked to be paid while employed, and whether a
kind of leave allows it, under forced row security.

Revision ID: pe_0018_leave_payouts
Revises: pe_0015_recruitment
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0018_leave_payouts"
down_revision = "pe_0015_recruitment"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "leave_encashments"


def upgrade() -> None:
    op.add_column(
        "leave_types",
        sa.Column(
            "paid_while_employed",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("leave_type_id", sa.Uuid(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("days", sa.Numeric(20, 6), nullable=False),
        sa.Column("status", sa.String(9), nullable=False),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payslip_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["tenant_id", column],
                [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
                name=f"fk_{_TABLE}_{column}",
                ondelete="RESTRICT",
            )
            for column, target in (
                ("employee_id", "employees"),
                ("leave_type_id", "leave_types"),
            )
        ),
        sa.CheckConstraint("days >= 0", name=f"ck_{_TABLE}_days"),
        sa.CheckConstraint("year >= 2000", name=f"ck_{_TABLE}_year"),
        sa.Index(f"ix_{_TABLE}_employee", "tenant_id", "employee_id", "status"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.drop_column("leave_types", "paid_while_employed", schema=_SCHEMA)
