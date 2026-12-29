"""The service walks: ending, suspension, speed, a late service and the
readiness check. Stand-ins only; no database.

New from the definitions; not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_network_control.models import ChangeStatus
from dotmac_services import network_link, pages, ports
from dotmac_services.contracts import CauseKind
from dotmac_services.rules import subscription_causes

from app.example import service_wiring


def test_a_staff_suspension_is_not_shown_as_a_pause() -> None:
    codes = frozenset({"staff"})
    assert subscription_causes("suspended", codes) == {"code:staff": CauseKind.HOLD}
    assert subscription_causes("paused", codes) == {"code:staff": CauseKind.ASKED}


def _ending(monkeypatch, *, status: str, asked: bool) -> list[str]:
    done: list[str] = []
    row = SimpleNamespace(id=uuid4(), subscription_id=uuid4())
    keeper = SimpleNamespace(
        facts=lambda *a: SimpleNamespace(status=status, causes=frozenset()),
        end=lambda ctx, subscription_id, reason: done.append("subscription"),
    )
    monkeypatch.setattr(pages, "get_service", lambda *a: row)
    monkeypatch.setattr(ports, "subscriptions", lambda: keeper)
    monkeypatch.setattr(pages, "follow_subscription", lambda *a, **k: None)
    monkeypatch.setattr(pages, "raise_cause", lambda *a, **k: done.append("service"))
    db = SimpleNamespace(get=lambda *a, **k: row)
    monkeypatch.setattr(pages, "confirm_worked", lambda: None)
    ctx = SimpleNamespace(db=db, tenant_id=uuid4(), actor_id="person:1")
    pages._end(ctx, row.id, {"why": "moving away", "end_subscription": asked})
    return done


def test_a_running_subscription_ends_first(monkeypatch) -> None:
    with pytest.raises(ActionRefused):
        _ending(monkeypatch, status="active", asked=False)
    assert _ending(monkeypatch, status="active", asked=True) == ["subscription"]
    assert _ending(monkeypatch, status="cancelled", asked=False) == ["service"]


def test_a_release_of_nothing_held_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(pages, "confirm_worked", lambda: None)
    monkeypatch.setattr(pages, "open_causes", lambda *a: [])
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: None),
        tenant_id=uuid4(),
        actor_id="person:1",
    )
    with pytest.raises(ActionRefused):
        pages._lift("hold")(ctx, uuid4(), {})


def test_the_end_preview_does_not_promise_what_the_run_refuses(monkeypatch) -> None:
    row = SimpleNamespace(
        id=uuid4(),
        subscription_id=uuid4(),
        status=SimpleNamespace(value="active"),
    )
    keeper = SimpleNamespace(
        facts=lambda *a: SimpleNamespace(status="active", causes=frozenset())
    )
    monkeypatch.setattr(pages, "get_service", lambda *a: row)
    monkeypatch.setattr(ports, "subscriptions", lambda: keeper)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    said = pages._contract_day(ctx, str(row.id), {})
    assert said.rows[0][1] != "Terminated"


def test_the_plans_speed_goes_to_the_login_server_upload_first(monkeypatch) -> None:
    service = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        subscription_id=uuid4(),
        fixed_address=None,
        delegated_range=None,
    )
    monkeypatch.setattr(ports, "plan_speeds", lambda *a: (50000, 10000))
    monkeypatch.setattr(ports, "speed_instead", lambda *a: None)
    speed = network_link._speed_of(object(), service)
    assert network_link._login_attributes(service, speed) == (
        ("rate_limit", "10000k/50000k"),
    )
    # the one place a policy says another speed
    monkeypatch.setattr(ports, "speed_instead", lambda *a: (2000, 512))
    assert network_link._speed_of(object(), service) == (2000, 512)


def test_the_app_says_when_charging_was_not_told_the_plans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = list(ports._CHARGING_TOLD)
    monkeypatch.setattr(ports, "starter", lambda: lambda *a: None)
    try:
        ports.bind_charging_told(lambda: False)
        with pytest.raises(RuntimeError, match="bind_installed_plans"):
            ports.installed_plans_bound()
        ports.bind_charging_told(lambda: True)
        assert ports.installed_plans_bound()
    finally:
        ports._CHARGING_TOLD[:] = held


def test_an_address_of_someone_else_is_not_a_place_to_move_to(monkeypatch) -> None:
    places = service_wiring._ServicePlaces()
    mine = SimpleNamespace(id=uuid4(), house_number="1", street="Road", postcode=None)
    monkeypatch.setattr(service_wiring, "_addresses", lambda *a: [mine])
    assert places.of_customer(None, uuid4(), uuid4(), str(mine.id)) == "1 Road"
    assert places.of_customer(None, uuid4(), uuid4(), str(uuid4())) is None


def test_the_device_choice_is_staffs_word_else_the_setting(monkeypatch) -> None:
    from types import SimpleNamespace

    from dotmac_services import running

    monkeypatch.setattr(running, "resolve_value", lambda *a, **k: "brings")
    row = SimpleNamespace(
        device_ref=None, end_device_ref=None, device_return="visit", tenant_id=None
    )
    assert running.device_return(None, row) == ""
    row.device_ref = "TEST-1"
    assert running.device_return(None, row) == "visit"
    row.device_return = None
    assert running.device_return(None, row) == "brings"
    monkeypatch.setattr(running, "resolve_value", lambda *a, **k: "nonsense")
    assert running.device_return(None, row) == "visit"


def test_a_login_says_why_the_line_is_not_as_ordered(monkeypatch: object) -> None:
    said = iter(["section-1", ChangeStatus.REFUSED, None])
    db = SimpleNamespace(scalar=lambda statement: next(said))
    monkeypatch.setattr(  # type: ignore[attr-defined]
        network_link.desired, "login_waits", lambda db, **said: "waiting to be sent"
    )
    assert network_link._login_waits(db, uuid4(), uuid4()) == (
        "the sign-in server refused it"
    )
    # nothing wished for this login: nothing to wait for
    assert network_link._login_waits(db, uuid4(), uuid4()) == ""
