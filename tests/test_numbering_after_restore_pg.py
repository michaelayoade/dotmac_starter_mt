"""The first number after a restore (D-1795), on PostgreSQL. Written new, not run.

The restores are written as the key command writes them, by the admin login."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from dotmac_kernel.app_health import NOT_WORKING, WORKING, HealthContext
from dotmac_kernel.cache import TenantScope
from dotmac_numbering import (
    DeclaredSeries,
    SeriesConfiguration,
    admin,
    allocate,
    change_format,
    declare_series,
    preview,
)
from dotmac_numbering.formats import series_version
from dotmac_numbering.health import HELD_SERIES
from dotmac_numbering.models import SeriesRepair
from dotmac_numbering.service import NumberingError, NumberingHeld
from sqlalchemy import create_engine, select, text

from tests.test_numbering_isolation import (
    _configure,
    _make_tenants,
    _race,
    _session,
    scratch,
)

__all__ = ["scratch"]

#: A day after the January the numbers are given for.
PAUSE = datetime(2026, 6, 15, 12, tzinfo=UTC)
JAN = date(2026, 1, 15)


def _restored(
    admin_url: str,
    *,
    tenant: uuid.UUID,
    last: int | None = None,
    read: bool = False,
    times: int = 1,
    at: datetime = PAUSE,
    period: str = "*",
) -> None:
    """The row of one restore; the database itself stays as the backup had it."""
    series = []
    if last is not None:
        series = [
            {"tenant": str(tenant), "series": "invoice", "period": period, "last": last}
        ]
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(
            text(
                "INSERT INTO public.app_restores (mark, restored_from, "
                "restored_until, confirmed_at, numbers, times) VALUES "
                "(:mark, :since, :until, now(), CAST(:numbers AS jsonb), :times)"
            ),
            {
                "mark": uuid.uuid4().hex,
                "since": at - timedelta(hours=2),
                "until": at,
                "numbers": json.dumps({"read": read, "series": series}),
                "times": times,
            },
        )
    engine.dispose()


def _take(url: str, tenant: uuid.UUID, on: date = JAN) -> str:
    with _session(url, tenant) as s:
        out = allocate(
            s,
            scope=TenantScope(tenant_id=tenant),
            series_code="invoice",
            reference_date=on,
            idempotency_key=uuid.uuid4().hex,
        )
        s.commit()
    return out.formatted_number


def _answer(
    url: str,
    tenant: uuid.UUID,
    answer: str = admin.NOT_ABOVE,
    said: dict[str, int] | None = None,
    prefix: str = "",
) -> None:
    with _session(url, tenant) as s:
        scope = TenantScope(tenant_id=tenant)
        admin.answer_after_restore(
            s,
            scope=scope,
            series_code="invoice",
            answer=answer,
            said=said or {},
            prefix=prefix,
            on=PAUSE.date(),
            seen=series_version(s, scope=scope, series_code="invoice"),
            actor="tester",
            actor_name="Tester",
        )
        s.commit()


def _held(url: str, tenant: uuid.UUID, on: date = JAN) -> None:
    with pytest.raises(NumberingHeld):
        _take(url, tenant, on)


def _ready(scratch) -> tuple[str, str, uuid.UUID]:
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))
    return admin_url, user_url, tenant


def test_a_read_number_is_gone_on_from_and_the_counter_moves_once(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    assert _take(user_url, tenant) == "INV-000001"
    _restored(admin_url, tenant=tenant, last=57, read=True)
    with _session(user_url, tenant) as s:
        shown = preview(
            s,
            scope=TenantScope(tenant_id=tenant),
            series_code="invoice",
            reference_date=JAN,
        )
    assert shown == "INV-000058"
    assert _take(user_url, tenant) == "INV-000058"
    assert _take(user_url, tenant) == "INV-000059"
    with _session(user_url, tenant) as s:
        (repair,) = s.scalars(select(SeriesRepair)).all()
        assert "57 was the last number" in repair.reason


def test_not_read_leaves_the_setting_free_times_the_restores(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    _take(user_url, tenant)
    _restored(admin_url, tenant=tenant, times=2)
    _held(user_url, tenant)
    with _session(user_url, tenant) as s, pytest.raises(NumberingHeld):
        preview(
            s,
            scope=TenantScope(tenant_id=tenant),
            series_code="invoice",
            reference_date=JAN,
        )
    _answer(user_url, tenant)
    assert _take(user_url, tenant) == "INV-000202"


def test_a_series_the_replaced_database_never_used_does_not_move(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    _restored(admin_url, tenant=tenant, read=True)
    assert _take(user_url, tenant) == "INV-000001"


def test_two_at_once_move_the_counter_once(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    _restored(admin_url, tenant=tenant, last=9, read=True)
    results, errors = _race(user_url, tenant, ("k1", "k2"))
    assert not errors, errors
    assert sorted(r.formatted_number for r in results) == ["INV-000010", "INV-000011"]


def test_only_a_month_begun_by_the_pause_moves(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(
            s,
            TenantScope(tenant_id=tenant),
            reset_policy="monthly",
            include_year=True,
            include_month=True,
        )
    _restored(admin_url, tenant=tenant)
    # long before the pause too: a document may have been dated there (D-1966)
    for held in (
        date(2026, 1, 15),
        date(2026, 5, 2),
        date(2026, 6, 30),
        date(2026, 7, 1),
    ):
        _held(user_url, tenant, held)
    assert _take(user_url, tenant, date(2026, 8, 1)).endswith("000001")
    _answer(user_url, tenant)
    assert _take(user_url, tenant, date(2026, 1, 15)).endswith("000101")
    assert _take(user_url, tenant, date(2026, 6, 30)).endswith("000101")
    assert _take(user_url, tenant, date(2026, 7, 1)).endswith("000001")


def test_the_highest_earlier_number_keeps_every_older_period_above_it(scratch):
    """D-1966: one number for all the periods further back, also for a month
    that had no counter in the backup."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(
            s,
            TenantScope(tenant_id=tenant),
            reset_policy="monthly",
            include_year=True,
            include_month=True,
        )
    assert _take(user_url, tenant, date(2026, 1, 15)).endswith("000001")
    _restored(admin_url, tenant=tenant)
    said = {"2026-05": 3, "2026-06": 4}
    with pytest.raises(NumberingError, match="earlier period"):
        _answer(user_url, tenant, admin.LAST_GIVEN, said)
    _answer(user_url, tenant, admin.LAST_GIVEN, said | {"earlier": 190})
    assert _take(user_url, tenant, date(2026, 1, 16)).endswith("000191")
    assert _take(user_url, tenant, date(2025, 11, 1)).endswith("000191")


def test_a_later_month_with_a_read_number_goes_past_it(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(
            s,
            TenantScope(tenant_id=tenant),
            reset_policy="monthly",
            include_year=True,
            include_month=True,
        )
    _restored(admin_url, tenant=tenant, last=7, read=True, period="2026-07")
    assert _take(user_url, tenant, date(2026, 7, 1)).endswith("000008")


def test_twice_what_was_given_lately_is_left_free(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    for _ in range(250):
        _take(user_url, tenant)
    soon = datetime.now(UTC) + timedelta(minutes=1)  # the database has its clock
    _restored(admin_url, tenant=tenant, at=soon)
    _answer(user_url, tenant)
    assert _take(user_url, tenant) == "INV-000751"


@pytest.mark.parametrize(("said", "gives"), [(200, "INV-000201"), (45, "INV-000102")])
def test_the_greater_of_the_proposal_and_the_said_number(scratch, said, gives):
    admin_url, user_url, tenant = _ready(scratch)
    _take(user_url, tenant)
    _restored(admin_url, tenant=tenant)
    _answer(user_url, tenant, admin.LAST_GIVEN, {"*": said})
    assert _take(user_url, tenant) == gives


def test_nobody_can_say_means_a_new_prefix(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    assert _take(user_url, tenant) == "INV-000001"
    _restored(admin_url, tenant=tenant)
    _answer(user_url, tenant, admin.NEW_PREFIX, prefix="INR")
    assert _take(user_url, tenant) == "INR-000002"


def test_a_second_restore_asks_again(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    _restored(admin_url, tenant=tenant)
    _answer(user_url, tenant)
    assert _take(user_url, tenant) == "INV-000101"
    _restored(admin_url, tenant=tenant, at=PAUSE + timedelta(days=1))
    _held(user_url, tenant)


def test_a_restart_planned_for_a_later_day_is_asked_at_once(scratch):
    """ "Never restarts" answered, then yearly from 1 January: that year's
    numbers are held until answered, so the page must offer the answer."""
    admin_url, user_url, tenant = _ready(scratch)
    scope = TenantScope(tenant_id=tenant)
    _restored(admin_url, tenant=tenant)
    _answer(user_url, tenant)
    with _session(user_url, tenant) as s:
        change_format(
            s,
            scope=scope,
            configuration=SeriesConfiguration(
                "invoice",
                prefix="INV-",
                min_digits=6,
                include_year=True,
                reset_policy="yearly",
            ),
            effective_from=date(PAUSE.year + 1, 1, 1),
            on=PAUSE.date(),
            changed_by="x",
            changed_by_name="X",
        )
        s.commit()
    later = date(PAUSE.year + 1, 1, 2)
    _held(user_url, tenant, later)
    with _session(user_url, tenant) as s:
        assert admin.asked_after_restore(s, scope=scope, series_code="invoice")
    _answer(user_url, tenant)
    assert _take(user_url, tenant, later)


def test_a_series_with_no_row_is_answered_where_it_is_declared(scratch):
    admin_url, user_url, tenant = _ready(scratch)
    scope = TenantScope(tenant_id=tenant)
    declare_series(
        lambda _db, _scope: [
            DeclaredSeries(
                "New ones",
                default=SeriesConfiguration("never.used", prefix="N-"),
            )
        ]
    )
    _restored(admin_url, tenant=tenant)
    with _session(user_url, tenant) as s:
        assert admin.asked_after_restore(s, scope=scope, series_code="never.used")
        admin.answer_after_restore(
            s,
            scope=scope,
            series_code="never.used",
            answer=admin.NOT_ABOVE,
            said={},
            prefix="",
            on=PAUSE.date(),
            seen=series_version(s, scope=scope, series_code="never.used"),
            actor="tester",
            actor_name="Tester",
        )
        s.commit()


def test_app_health_names_a_held_series_until_it_is_answered(scratch, monkeypatch):
    """D-1936."""
    # declare_series holds for the whole process: no other case's series here
    monkeypatch.setattr(admin, "declared_series", lambda db, scope: {})
    admin_url, user_url, tenant = _ready(scratch)
    _take(user_url, tenant)

    def line() -> tuple[str, str]:
        with _session(user_url, tenant) as s:
            (found,) = HELD_SERIES.read(HealthContext(app=None, db=s, tenant_id=tenant))
        return found.value, found.state

    assert line() == ("0", WORKING)
    _restored(admin_url, tenant=tenant)
    value, state = line()
    assert state == NOT_WORKING and value.startswith("1: ")
    _answer(user_url, tenant)
    assert line() == ("0", WORKING)


def test_the_old_prefix_stays_away_after_nobody_can_say(scratch):
    """D-1938."""
    admin_url, user_url, tenant = _ready(scratch)
    _take(user_url, tenant)
    _restored(admin_url, tenant=tenant)
    _answer(user_url, tenant, admin.NEW_PREFIX, prefix="INR")

    def give(prefix: str) -> None:
        with _session(user_url, tenant) as s:
            scope = TenantScope(tenant_id=tenant)
            look = admin.series_view(
                s, scope=scope, series_code="invoice", on=PAUSE.date()
            ).configuration
            admin.set_format(
                s,
                scope=scope,
                configuration=replace(look, prefix=prefix),
                on=PAUSE.date(),
                effective_from=None,
                seen=series_version(s, scope=scope, series_code="invoice"),
                actor="tester",
                actor_name="Tester",
            )
            s.commit()

    with pytest.raises(NumberingError, match="used before the restore"):
        give("INV")
    give("INS")
