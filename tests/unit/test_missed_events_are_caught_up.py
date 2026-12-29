"""Every event that would be lost for good names a daily catch-up that runs."""

from __future__ import annotations

from importlib import import_module

import pytest
from dotmac_kernel.contributions import Absence


@pytest.mark.parametrize(
    "manifest,attr,handler,job,point",
    [
        (
            "dotmac_service_changes.manifest",
            "module",
            "service_changes.visit_done",
            "catch_up_visits",
            "service_changes.visits",
        ),
        (
            "dotmac_services.manifest",
            "module_with_events",
            "services.installed",
            "catch_up_installations",
            "services.installations",
        ),
        (
            "dotmac_pon_access.manifest",
            "module",
            "pon_access.service_ended",
            "catch_up_ended_services",
            "pon_access.ended_services",
        ),
    ],
)
def test_the_handler_names_a_daily_job_that_asks_even_a_giver_that_is_off(
    manifest: str, attr: str, handler: str, job: str, point: str
) -> None:
    module = getattr(import_module(manifest), attr)
    heard = next(h for h in module.event_handlers if h.name == handler)
    assert heard.after_absence == job
    assert next(j for j in module.jobs if j.code == job).interval_seconds == 86_400
    found = next(p for p in module.extension_points if p.name == point)
    assert found.absent is Absence.STILL_ASKED


def test_a_caught_up_visit_keeps_its_own_day() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_service_changes.contracts import ServiceChangeStatus
    from dotmac_service_changes.events import mark_visit_done

    tenant_id, finished = uuid4(), datetime(2026, 1, 2, tzinfo=UTC)
    row = SimpleNamespace(
        tenant_id=tenant_id,
        requested_offer_reference=None,
        status=ServiceChangeStatus.APPROVED,
        visit_done_at=None,
        old_device=None,
    )
    db = SimpleNamespace(get=lambda *a: row, flush=lambda: None)
    mark_visit_done(db, tenant_id, uuid4(), "", finished)
    assert row.visit_done_at == finished


def test_a_caught_up_installation_keeps_its_own_day(monkeypatch) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_services import running

    row = SimpleNamespace(installed_at=None, last_installed_at=None)
    monkeypatch.setattr(running, "get_service", lambda *a: row)
    monkeypatch.setattr(running, "try_start", lambda *a, **k: "ordered")
    finished = datetime(2026, 1, 2, tzinfo=UTC)
    running.installed(
        None,
        tenant_id=uuid4(),
        service_id=uuid4(),
        actor_ref="event",
        now=datetime(2026, 2, 1, tzinfo=UTC),
        finished=finished,
    )
    assert row.installed_at == row.last_installed_at == finished


def test_a_hold_missed_while_services_was_off_is_asked_again() -> None:
    from dotmac_services.manifest import module_with_events as services

    listener = next(
        h for h in services.event_handlers if h.name == "services.collections_hold"
    )
    assert listener.after_absence == "catch_up_holds"
    assert any(job.code == "catch_up_holds" for job in services.jobs)


def test_an_off_collections_list_of_holds_is_not_acted_on() -> None:
    from dotmac_kernel.contributions import Absence
    from dotmac_services.manifest import module_with_events as services

    point = next(
        p for p in services.extension_points if p.name == "services.account_holds"
    )
    assert point.absent is Absence.LEFT_OUT


def test_a_service_is_held_before_what_is_said_of_it_is_read(monkeypatch) -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_services import events

    order: list[str] = []

    class Db:
        def scalar(self, query):
            order.append("read")

        def scalars(self, query):
            return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(events, "get_service", lambda *a: order.append("lock"))
    monkeypatch.setattr(events.ports, "report_order", lambda: lambda *a: "same")
    events._access(
        Db(),
        uuid4(),
        [SimpleNamespace(id=uuid4())],
        source=events.CauseSource.COLLECTIONS,
        source_ref="hold:x",
        active=True,
        version=1,
    )
    assert order == ["lock", "read"]


def test_a_hold_caught_up_reaches_a_service_moved_to_another_account(
    monkeypatch,
) -> None:
    # D-872: stopped for one account, moved to another, the first pays while
    # services is off. The job asks what the listener asks: also what carries it.
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_services import events

    subject = f"{events._ACCOUNT}{uuid4()}"
    listed = SimpleNamespace(standing=lambda db, tenant: [(subject, False, 2)])
    asked: list[str] = []
    monkeypatch.setattr(
        events,
        "active_contributions",
        lambda point: [SimpleNamespace(target=listed)],
    )
    monkeypatch.setattr(
        events.ports,
        "subscriptions",
        lambda: SimpleNamespace(on_account=lambda *a: []),
    )
    monkeypatch.setattr(
        events, "_running", lambda db, tenant, which: asked.append(str(which)) or []
    )
    tenant_id = uuid4()
    events.catch_up_holds(
        SimpleNamespace(transaction=nullcontext),
        None,
        SimpleNamespace(tenant_id=tenant_id),
    )
    said = {"subject_ref": subject, "active": False, "source_version": 2}
    events.collections_hold(SimpleNamespace(tenant_id=tenant_id, payload=said), None)
    assert asked[0] == asked[1]
    assert "service_causes" in asked[0]
