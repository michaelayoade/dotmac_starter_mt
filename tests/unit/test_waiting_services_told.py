"""A start held because two services name a device is planned again once the
names are right, somebody hears of it, and an alarm for an empty role reaches the
super administrators (D-951, D-952). Not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_control import desired
from dotmac_network_control.models import ChangeStatus
from dotmac_network_observability import troubles
from dotmac_services import network_alarms_link, network_link

HELD = "not sent: this device is also recorded with another service"


def _service(**more):
    values = {
        "id": uuid4(),
        "device_ref": "Ab1",
        "status": "active",
        "label": "Fibre",
        "customer_reference": "MADE-UP-1",
        "network_on": True,
        "network_problem": None,
    }
    return SimpleNamespace(**{**values, **more})


def _follow(monkeypatch, *, anothers: bool):
    """``follow`` of a start held as it was sent, with the names as said."""
    service = _service()
    held = SimpleNamespace(
        state=ChangeStatus.NOT_SENT, reason=HELD, before_at=datetime.now(UTC)
    )
    section = SimpleNamespace(id=uuid4(), difference="enable", wanted_at=None)
    planned: list = []
    monkeypatch.setattr(network_link, "link_on", lambda *a: True)
    monkeypatch.setattr(network_link, "_device_is_anothers", lambda *a: anothers)
    monkeypatch.setattr(network_link, "_held_for_another", lambda *a: held)
    monkeypatch.setattr(desired, "access_of", lambda *a: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        desired, "plan_change", lambda db, **said: planned.append(said["section_id"])
    )
    found = iter([None, section, held])  # no login, then the section and change
    db = SimpleNamespace(
        scalar=lambda query: next(found), get=lambda model, key: service
    )
    said = network_link._Network().follow(db, uuid4(), service.id)
    return service, section, planned, said


def test_while_two_services_name_it_nothing_is_planned_or_confirmed(
    monkeypatch,
) -> None:
    service, _, planned, said = _follow(monkeypatch, anothers=True)
    assert planned == []
    assert service.network_on is None
    assert "another service" in said


def test_a_start_held_as_sent_is_planned_again_once_the_names_are_right(
    monkeypatch,
) -> None:
    _, section, planned, _ = _follow(monkeypatch, anothers=False)
    assert planned == [section.id]


def test_the_alarm_names_both_services(monkeypatch) -> None:
    one = _service()
    other = _service(label="Radio", customer_reference="MADE-UP-2")
    monkeypatch.setattr(network_link, "_device_is_anothers", lambda *a: True)
    found = iter([None, other])
    db = SimpleNamespace(scalar=lambda query: next(found))
    line = network_alarms_link._waiting_line(db, uuid4(), one)
    assert "MADE-UP-1" in line and "MADE-UP-2" in line


def test_a_role_nobody_holds_is_told_to_the_super_administrators(monkeypatch) -> None:
    monkeypatch.setattr(troubles, "held", lambda db, tenant, role: role == "noc")
    assert troubles.reached(None, uuid4(), {"noc"}) == {"noc"}
    assert troubles.reached(None, uuid4(), {"empty"}) == {"super_administrator"}
    assert troubles.reached(None, uuid4(), set()) == {"super_administrator"}


def test_at_no_minutes_the_line_still_opens_and_only_the_message_stays_away(
    monkeypatch,
) -> None:
    service = _service(
        activated_at=datetime.now(UTC) - timedelta(days=1), network_on=None
    )
    monkeypatch.setattr(network_alarms_link, "resolve_value", lambda *a, **k: 0)
    monkeypatch.setattr(network_alarms_link, "link_on", lambda *a: True)
    monkeypatch.setattr(network_alarms_link, "is_on", lambda status: True)
    monkeypatch.setattr(network_alarms_link, "_waiting_line", lambda *a: "line")
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda: []),
        scalars=lambda query: [service],
    )
    waiting = network_alarms_link._Waiting()

    assert waiting.rising(db, uuid4()) == ["line"]
    assert waiting.quiet(db, uuid4()) is True
    source = SimpleNamespace(code="services_network_alarms", target=waiting)
    monkeypatch.setattr(troubles, "active_contributions", lambda point: (source,))
    assert troubles.quiet(db, uuid4()) == {"troubles:services_network_alarms"}
