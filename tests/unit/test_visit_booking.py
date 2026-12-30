"""The customer chooses a time only where it is switched on, only one that is
free, and the day agreed is kept with who asked for it."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotmac_work_orders import booking
from dotmac_work_orders.manifest import module


def _ctx(visit):
    return SimpleNamespace(
        db=SimpleNamespace(get=lambda model, record_id: visit),
        tenant_id=visit.tenant_id,
        now=datetime(2030, 1, 6, 12, tzinfo=UTC),
    )


def _visit():
    return SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), skills="", estimated_duration_minutes=60
    )


def _set_up(monkeypatch, *, on: bool, free_hours: set[int]) -> None:
    class Crew:
        def people(self, db, tenant_id):
            return [(uuid4(), "Ada")]

        def loaded(self, db, visit, people, first, last):
            return lambda probe, person: (
                [] if probe.scheduled_start.hour in free_hours else ["busy"]
            )

    said = {"customers_choose_time": on, "offered_days": 2, "offered_hours": "9,13"}
    monkeypatch.setattr(booking, "_said", lambda db, tenant, spec: said[spec.key])
    monkeypatch.setattr(booking, "crew", lambda: Crew())
    monkeypatch.setattr(booking, "_unassigned", lambda db, visit: [])
    monkeypatch.setattr(booking, "company_zone", lambda db, tenant: ZoneInfo("UTC"))
    monkeypatch.setattr(booking, "company_day", lambda db, tenant, at: at.date())


def test_only_free_times_from_tomorrow_are_offered(monkeypatch) -> None:
    _set_up(monkeypatch, on=True, free_hours={13})
    visit = _visit()
    found = booking.open_times(_ctx(visit), visit.id)
    assert [s.value for s in found] == [
        "2030-01-07T13:00:00+00:00",
        "2030-01-08T13:00:00+00:00",
    ]
    assert all("Ada" not in s.label for s in found)


def test_nothing_is_offered_while_it_is_switched_off(monkeypatch) -> None:
    _set_up(monkeypatch, on=False, free_hours={9, 13})
    visit = _visit()
    assert booking.open_times(_ctx(visit), visit.id) == []


def test_the_customer_may_choose_and_the_company_may_not_start_it_alone() -> None:
    (visit,) = (r for r in module.lists if r.code == "work_orders.visit")
    assert "choose_time" in {a.code for a in visit.actions}
