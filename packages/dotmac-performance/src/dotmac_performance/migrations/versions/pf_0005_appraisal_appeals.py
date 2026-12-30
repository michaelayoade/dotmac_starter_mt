"""Appraisal appeals, and who may and may never read each one.

Revision ID: pf_0005_appraisal_appeals
Revises: pf_0004_meeting_reports
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pf_0005_appraisal_appeals"
down_revision = "pf_0004_meeting_reports"
branch_labels = None

REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "staff_directory_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_perf"
_APPEALS = "appraisal_appeals"
_PEOPLE = "appeal_people"


def _common(table: str) -> tuple[object, ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    )


def _isolate(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def _moment(name: str, required: bool = False) -> sa.Column[object]:
    if required:
        return sa.Column(
            name,
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        )
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _APPEALS,
        *_common(_APPEALS),
        _moment("created_at", True),
        _moment("updated_at", True),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("appraisal_id", sa.String(36)),
        sa.Column("about", sa.String(160), nullable=False),
        sa.Column("grounds", sa.String(4000), nullable=False),
        sa.Column("status", sa.String(13), nullable=False),
        sa.Column("upheld", sa.String(6)),
        sa.Column("decision", sa.String(2000)),
        sa.Column("notes", sa.String(20000)),
        _moment("sent_at"),
        _moment("decided_at"),
        sa.Column("entered_why", sa.String(500)),
        sa.CheckConstraint(
            "status IN ('draft', 'raised', 'being_handled', 'decided', 'closed', "
            "'taken_back', 'removed')",
            name=f"ck_{_APPEALS}_status",
        ),
        sa.CheckConstraint(
            "upheld IN ('yes', 'partly', 'no')", name=f"ck_{_APPEALS}_upheld"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name=f"fk_{_APPEALS}_employee_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_APPEALS}_employee_id",
        _APPEALS,
        ["tenant_id", "employee_id"],
        schema=_SCHEMA,
    )
    _isolate(_APPEALS)
    op.create_table(
        _PEOPLE,
        *_common(_PEOPLE),
        sa.Column("appeal_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(8), nullable=False),
        sa.Column("why", sa.String(8), nullable=False),
        sa.Column("added_by_party_id", sa.Uuid(), nullable=False),
        _moment("added_at", True),
        sa.UniqueConstraint(
            "tenant_id",
            "appeal_id",
            "employee_id",
            "role",
            name="uq_appeal_people_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "appeal_id"],
            [f"{_SCHEMA}.{_APPEALS}.tenant_id", f"{_SCHEMA}.{_APPEALS}.id"],
            name="fk_appeal_people_appeal_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    _isolate(_PEOPLE)


def downgrade() -> None:
    op.drop_table(_PEOPLE, schema=_SCHEMA)
    op.drop_table(_APPEALS, schema=_SCHEMA)
