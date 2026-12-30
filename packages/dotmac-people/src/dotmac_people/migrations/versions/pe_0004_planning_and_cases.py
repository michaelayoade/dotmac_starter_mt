"""pe_0004_planning_and_cases: hour rates, dated staff changes, proposed
absences, rota shifts and swaps, the handbook and discipline cases.

Every table is the company's own rows under forced row security.

Revision ID: pe_0004_planning_and_cases
Revises: pe_0003_company_calendar
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0004_planning_and_cases"
down_revision = "pe_0003_company_calendar"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_people"
_TABLES = (
    "hour_rates",
    "staff_changes",
    "absence_proposals",
    "rota_shifts",
    "rota_swaps",
    "handbook_documents",
    "handbook_acknowledgements",
    "discipline_cases",
)


def _id(name: str, needed: bool = True) -> Any:
    return sa.Column(name, sa.Uuid(), nullable=not needed)


def _text(name: str, length: int | None, needed: bool = True) -> Any:
    held = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, held, nullable=not needed)


def _day(name: str) -> Any:
    return sa.Column(name, sa.Date(), nullable=False)


def _moment(name: str) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _status(start: str) -> Any:
    return sa.Column("status", sa.String(12), server_default=start, nullable=False)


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
        "hour_rates",
        _id("designation_id", False),
        _id("grade_id", False),
        _day("from_day"),
        sa.Column("rate", sa.Numeric(20, 6), nullable=False),
        _text("currency_code", 3),
        _to("hour_rates", "designation_id", "designations"),
        _to("hour_rates", "grade_id", "grades"),
        sa.CheckConstraint(
            "(designation_id IS NULL) <> (grade_id IS NULL)",
            name="ck_hour_rates_one_of",
        ),
        sa.CheckConstraint("rate >= 0", name="ck_hour_rates_rate"),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$'", name="ck_hour_rates_currency"
        ),
    )
    _create(
        "staff_changes",
        _id("employee_id"),
        _day("from_day"),
        _id("department_id", False),
        _id("designation_id", False),
        _id("grade_id", False),
        _text("note", 400, False),
        _status("planned"),
        _to("staff_changes", "employee_id", "employees"),
        _to("staff_changes", "department_id", "departments"),
        _to("staff_changes", "designation_id", "designations"),
        _to("staff_changes", "grade_id", "grades"),
        sa.CheckConstraint(
            "status IN ('planned', 'applied', 'cancelled')",
            name="ck_staff_changes_status",
        ),
    )
    _create(
        "absence_proposals",
        _id("employee_id"),
        _day("on_day"),
        _status("proposed"),
        _to("absence_proposals", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "on_day", name="uq_absence_proposals_day"
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'confirmed', 'dismissed')",
            name="ck_absence_proposals_status",
        ),
    )
    _create(
        "rota_shifts",
        _id("employee_id"),
        _moment("starts_at"),
        _moment("ends_at"),
        _status("draft"),
        _to("rota_shifts", "employee_id", "employees"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_rota_shifts_times"),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'cancelled')",
            name="ck_rota_shifts_status",
        ),
    )
    _create(
        "rota_swaps",
        _id("shift_id"),
        _id("to_employee_id"),
        _status("asked"),
        _to("rota_swaps", "shift_id", "rota_shifts"),
        _to("rota_swaps", "to_employee_id", "employees"),
        sa.CheckConstraint(
            "status IN ('asked', 'approved', 'refused')",
            name="ck_rota_swaps_status",
        ),
    )
    _create(
        "handbook_documents",
        _text("title", 160),
        _text("edition", 40),
        _text("body", None),
        _status("draft"),
        sa.UniqueConstraint(
            "tenant_id", "title", "edition", name="uq_handbook_edition"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_handbook_documents_status",
        ),
    )
    _create(
        "handbook_acknowledgements",
        _id("document_id"),
        _id("employee_id"),
        _moment("read_at"),
        _to("handbook_acknowledgements", "document_id", "handbook_documents"),
        _to("handbook_acknowledgements", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id", "document_id", "employee_id", name="uq_handbook_read"
        ),
    )
    _create(
        "discipline_cases",
        _id("employee_id"),
        _text("title", 160),
        _text("details", 4000),
        _text("outcome", 1000, False),
        _status("draft"),
        _to("discipline_cases", "employee_id", "employees"),
        sa.CheckConstraint(
            "status IN ('draft', 'opened', 'decided', 'closed')",
            name="ck_discipline_cases_status",
        ),
    )


def downgrade() -> None:
    for name in reversed(_TABLES):
        op.drop_table(name, schema=_SCHEMA)
