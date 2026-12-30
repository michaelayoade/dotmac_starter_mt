"""pe_0012_company_events: company events and who is invited, under forced row
security.

Revision ID: pe_0012_company_events
Revises: pe_0011_case_answer
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0012_company_events"
down_revision = "pe_0011_case_answer"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_people"


def _id(name: str, needed: bool = True) -> Any:
    return sa.Column(name, sa.Uuid(), nullable=not needed)


def _text(name: str, length: int | None, needed: bool = True) -> Any:
    held = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, held, nullable=not needed)


def _day(name: str) -> Any:
    return sa.Column(name, sa.Date(), nullable=False)


def _moment(name: str) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _to(table: str, column: str, target: str) -> Any:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


def _create(name: str, *parts: Any) -> None:
    op.create_table(
        name,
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
        *parts,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _create(
        "company_events",
        _text("title", 160),
        _day("on_day"),
        _text("time_of_day", 40, False),
        _text("venue", 160, False),
        _text("details", 2000, False),
        sa.Column("status", sa.String(12), server_default="planned", nullable=False),
        sa.CheckConstraint(
            "status IN ('planned', 'cancelled')", name="ck_company_events_status"
        ),
    )
    _create(
        "event_invitations",
        _id("event_id"),
        _id("employee_id"),
        _text("title", 160),
        _day("on_day"),
        _text("time_of_day", 40, False),
        _text("venue", 160, False),
        sa.Column("status", sa.String(12), server_default="invited", nullable=False),
        sa.Column(
            "called_off", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        _to("event_invitations", "event_id", "company_events"),
        _to("event_invitations", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id", "event_id", "employee_id", name="uq_event_invitee"
        ),
        sa.CheckConstraint(
            "status IN ('invited', 'yes', 'no')", name="ck_event_invitations_status"
        ),
    )


def downgrade() -> None:
    for name in ("event_invitations", "company_events"):
        op.drop_table(name, schema=_SCHEMA)
