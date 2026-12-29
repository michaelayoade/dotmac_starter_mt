"""pe_0003_company_calendar: the company's one calendar replaces people's own
holidays and weekly days off.

Rows written, tenant by tenant under its own row security: each holiday becomes
a day off of the company (a day already there stays), and chosen weekly days off
become the default calendar. Counted before and after; a mismatch refuses the
whole step. Approved leave keeps the days it was counted with.

Revision ID: pe_0003_company_calendar
Revises: pe_0002_staff_leave
"""

# S608: only this file's own constant names are written into SQL; values are bound.

from __future__ import annotations

import logging
from uuid import uuid4

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0003_company_calendar"
down_revision = "pe_0002_staff_leave"
branch_labels = None

REQUIRES = ("company_calendar.v1", "tenant_settings.v1")
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(("company_calendar.v1",))

_WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_log = logging.getLogger("alembic.runtime.migration")


def _count(bind: sa.Connection, tenant: object) -> tuple[int, int]:
    """Holidays held, and how many of them the company calendar has."""
    held, there = bind.execute(
        sa.text(
            "SELECT count(*), count(d.id) FROM mod_people.holidays h "
            "LEFT JOIN public.company_days_off d "
            "ON d.tenant_id = h.tenant_id AND d.day = h.on_day "
            "WHERE h.tenant_id = :tenant"
        ),
        {"tenant": tenant},
    ).one()
    return held, there


def _weekdays(bind: sa.Connection, tenant: object) -> str | None:
    """The worked days the company had chosen here, if it had chosen."""
    said = bind.scalar(
        sa.text(
            "SELECT value_text FROM public.domain_settings "
            "WHERE tenant_id = :tenant AND scope_kind = 'tenant' "
            "AND domain = 'people' AND key = 'weekly_days_off'"
        ),
        {"tenant": tenant},
    )
    if said is None:
        return None
    off = {word.strip() for word in said.lower().split(",")}
    return ",".join(str(n) for n, name in enumerate(_WEEKDAYS) if name not in off)


def _carry(bind: sa.Connection, tenant: object) -> None:
    held, already = _count(bind, tenant)
    for day, name in bind.execute(
        sa.text(
            "SELECT on_day, name FROM mod_people.holidays WHERE tenant_id = :tenant"
        ),
        {"tenant": tenant},
    ).all():
        bind.execute(
            sa.text(
                "INSERT INTO public.company_days_off (id, tenant_id, day, name) "
                "VALUES (:id, :tenant, :day, :name) "
                "ON CONFLICT (tenant_id, day) DO NOTHING"
            ),
            {"id": uuid4(), "tenant": tenant, "day": day, "name": name[:120]},
        )
    _, after = _count(bind, tenant)
    _log.info(
        "company calendar, tenant %s: %s holidays, %s there before, %s after",
        tenant,
        held,
        already,
        after,
    )
    if after != held:
        raise RuntimeError(f"holidays carried {after} of {held}: nothing is changed")

    worked = _weekdays(bind, tenant)
    default = bind.execute(
        sa.text(
            "SELECT working_days, holidays_off FROM public.company_calendars "
            "WHERE tenant_id = :tenant AND is_default"
        ),
        {"tenant": tenant},
    ).one_or_none()
    if default is None:
        if worked is None or worked == "0,1,2,3,4":
            return  # what the calendar answers with when none is kept
        if not worked:
            raise RuntimeError("every weekday is a day off: correct the setting")
        bind.execute(
            sa.text(
                "INSERT INTO public.company_calendars (id, tenant_id, code, name, "
                "working_days, day_start, day_end, holidays_off, is_default) "
                "VALUES (:id, :tenant, 'company', 'Company', :worked, 540, 1020, "
                "true, true)"
            ),
            {"id": uuid4(), "tenant": tenant, "worked": worked},
        )
        return
    # A calendar already chosen must count as people did, or leave would change
    # without anybody saying so.
    kept, holidays_off = default
    expected = worked if worked is not None else "0,1,2,3,4"
    if kept != expected or (held and not holidays_off):
        raise RuntimeError(
            f"tenant {tenant}: the default calendar counts days differently from "
            "leave (weekdays or holidays); make them agree, then upgrade"
        )


def upgrade() -> None:
    bind = op.get_bind()
    require_prerequisites(bind, REQUIRES)
    setting = sa.text(
        "SELECT pg_catalog.set_config('app.current_tenant', :tenant, true)"
    )
    for tenant in bind.scalars(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(setting, {"tenant": str(tenant)})
        _carry(bind, tenant)
    bind.execute(setting, {"tenant": ""})
    op.drop_table("holidays", schema="mod_people")


def downgrade() -> None:
    op.create_table(
        "holidays",
        sa.Column("on_day", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_holidays_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_holidays_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "on_day", name="uq_holidays_day"),
        schema="mod_people",
    )
    op.execute("ALTER TABLE mod_people.holidays ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.holidays FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY holidays_tenant_isolation ON mod_people.holidays "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.holidays TO app_user"
    )
    bind = op.get_bind()
    setting = sa.text(
        "SELECT pg_catalog.set_config('app.current_tenant', :tenant, true)"
    )
    for tenant in bind.scalars(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(setting, {"tenant": str(tenant)})
        bind.execute(
            sa.text(
                "INSERT INTO mod_people.holidays (id, tenant_id, on_day, name) "
                "SELECT id, tenant_id, day, name FROM public.company_days_off "
                "WHERE tenant_id = :tenant"
            ),
            {"tenant": tenant},
        )
    bind.execute(setting, {"tenant": ""})
