"""Hourly seals over the history, and what each check of them found.

Two new tables, a company's own rows under forced row security, which the
application may read and add to and nothing else. Nothing is copied or filled
in.

An index on the history by time: every save that writes history waits while the
index is made, so upgrade an installation with a large history in a quiet hour.

Revision ID: 0075_history_seals
Revises: 0072_audit_record_time
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0075_history_seals"
down_revision = "0072_audit_record_time"
branch_labels = None
depends_on = None

_TIMED = "ix_audit_events_tenant_created"


def _company() -> sa.Column:
    return sa.Column("tenant_id", sa.Uuid(), nullable=False)


def _own_rows(table: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON public.{table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM app_user")
    op.execute(f"GRANT SELECT, INSERT ON public.{table} TO app_user")
    op.execute(f"GRANT SELECT, INSERT ON public.{table} TO app_admin")


def upgrade() -> None:
    op.create_table(
        "audit_seals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _company(),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("lower_at", sa.DateTime(timezone=True)),
        sa.Column("upper_at", sa.DateTime(timezone=True)),
        sa.Column(
            "sealed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("entries", postgresql.JSONB(), nullable=False),
        sa.Column("previous", sa.String(64), nullable=False),
        sa.Column("seal", sa.String(64), nullable=False),
        sa.Column("note", sa.String(255), nullable=False),
        sa.Column("by", sa.String(160), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("tenant_id", "number", name="uq_audit_seals_number"),
    )
    op.create_table(
        "audit_seal_checks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _company(),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seals", sa.Integer(), nullable=False),
        sa.Column("problems", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("late", sa.Integer(), nullable=False),
        sa.Column("said", sa.String(1000), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "uq_audit_seals_hour",
        "audit_seals",
        ["tenant_id", "upper_at"],
        unique=True,
        postgresql_where=sa.text("kind = 'hour'"),
    )
    op.create_index(
        "ix_audit_seal_checks_company",
        "audit_seal_checks",
        ["tenant_id", "checked_at"],
    )
    _own_rows("audit_seals")
    _own_rows("audit_seal_checks")
    op.create_index(_TIMED, "audit_events", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_index(_TIMED, table_name="audit_events")
    op.drop_table("audit_seal_checks")
    op.drop_table("audit_seals")
