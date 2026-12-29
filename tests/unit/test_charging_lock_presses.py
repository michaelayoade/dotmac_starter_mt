"""Who presses, and what the presses about charging and prepaid stops take."""

from __future__ import annotations

import tomllib
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch, service_stops_link, stop_press
from dotmac_money_flows.manifest import module
from dotmac_subscriptions import settings as subscription_settings
from dotmac_subscriptions import stop_warnings

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/packs"
TENANT = uuid.uuid4()
SWITCH, STOP = charging_switch.SWITCH, charging_switch.STOP


def _pack() -> tuple[set[str], dict[str, dict]]:
    found = tomllib.loads((PACK / "standard.toml").read_text("utf-8"))
    return set(found["nobody"]), {role["slug"]: role for role in found["role"]}


def test_no_role_in_the_pack_switches_charging_on() -> None:
    nobody, roles = _pack()
    assert SWITCH in nobody
    assert [s for s, r in roles.items() if SWITCH in r.get("rights", ())] == []
    assert SWITCH in roles["head_of_finance"]["without"]  # offered to take back


def test_only_the_head_of_finance_has_switching_off_from_the_pack() -> None:
    _, roles = _pack()
    held = [s for s, r in roles.items() if STOP in r.get("rights", ())]
    assert held == ["head_of_finance"]


@pytest.mark.parametrize("code", [SWITCH, STOP])
def test_both_rights_are_held_by_nobody(code) -> None:
    (spec,) = [p for p in module.permissions if p.code == code]
    assert spec.held_by_nobody and spec.sensitive


def _ports(monkeypatch, *, stoppers: bool = True) -> list:
    chosen: list = []
    stopper = SimpleNamespace(choose=lambda *a: chosen.append(a[2]))
    warning = SimpleNamespace(numbers=lambda *a: [])
    monkeypatch.setattr(
        stop_press,
        "_ports",
        lambda point: (
            ([stopper] if stoppers else [])
            if point == stop_press.STOP_PRESS_POINT
            else [warning]
        ),
    )
    person = SimpleNamespace(id=uuid.uuid4())
    monkeypatch.setattr(stop_press, "signed_in_person", lambda db: person)
    return chosen


def test_stops_are_not_turned_on_without_a_stopper(monkeypatch) -> None:
    chosen = _ports(monkeypatch, stoppers=False)
    with pytest.raises(ConflictError):
        stop_press.choose_stops(None, TENANT, stop=True, why="why")
    assert chosen == []


@pytest.mark.parametrize("stop", [True, False])
def test_the_answer_is_saved_as_given(monkeypatch, stop) -> None:
    chosen = _ports(monkeypatch)
    stop_press.choose_stops(None, TENANT, stop=stop, why="why")
    assert chosen == [stop]


def test_nobody_signed_in_decides_nothing(monkeypatch) -> None:
    chosen = _ports(monkeypatch)
    monkeypatch.setattr(stop_press, "signed_in_person", lambda db: None)
    with pytest.raises(ConflictError):
        stop_press.choose_stops(None, TENANT, stop=False, why="why")
    assert chosen == []


def test_the_stop_switch_is_written_by_its_press_only() -> None:
    assert service_stops_link.STOP_UNPAID.owned_by == stop_press.STOPS_COMMAND
    pages = service_stops_link.module.settings_pages
    keys = [field.key for page in pages for field in page.fields]
    assert service_stops_link.STOP_UNPAID.key not in keys
    assert [page.manage for page in pages] == [SWITCH]


def test_no_days_of_warning_can_be_typed_as_none() -> None:
    """ "Without warning" is a choice of the press, never a number."""
    spec = subscription_settings.PREPAID_WARN_DAYS
    assert (spec.min_value, spec.max_value, spec.default) == (1, 90, 3)
    assert spec.write_check is None


def test_no_will_stop_message_once_stops_are_off(monkeypatch) -> None:
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    monkeypatch.setattr(
        stop_warnings,
        "stops_apply",
        stand_in(stop_warnings.stops_apply, lambda *a: False),
    )
    key = f"bounce:{uuid.uuid4()}:1:2027-01-31"
    assert stop_warnings._still_to_stop(None, TENANT, key) is not None
