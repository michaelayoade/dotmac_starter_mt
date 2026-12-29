"""A duty's rhythm, terms and switch are declared actions on its record."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import calendar, web
from dotmac_compliance_reporting.duty_actions import DUTY_ACTIONS, MANAGE
from dotmac_compliance_reporting.service import ComplianceRefused
from dotmac_kernel.lists import ActionRefused

_ACTIONS = {action.code: action for action in DUTY_ACTIONS}


def _ctx():
    return SimpleNamespace(db=object(), tenant_id=uuid4(), actor_id=str(uuid4()))


def _kept(monkeypatch, name):
    said: list = []
    monkeypatch.setattr(calendar, name, lambda db, **kw: said.append(kw))
    return said


def test_each_action_asks_the_right_to_set_up_duties() -> None:
    assert set(_ACTIONS) == {"calendar", "term", "switch"}
    assert {action.rights for action in DUTY_ACTIONS} == {MANAGE}


def test_the_pages_setup_forms_are_gone() -> None:
    paths = {route.path for route in web.router.routes}
    for gone in ("calendar", "terms", "switch"):
        assert f"/compliance/duties/{gone}" not in paths


def test_the_rhythm_goes_to_the_calendars_command(monkeypatch) -> None:
    said = _kept(monkeypatch, "set_calendar")
    ctx, duty = _ctx(), uuid4()
    values = {"every": "monthly", "first_period": "2026-07-01", "role": "accountant"}
    _ACTIONS["calendar"].run(ctx, duty, values)
    (kw,) = said
    assert kw["duty_id"] == duty and kw["starts_on"] == date(2026, 7, 1)
    assert kw["responsible_party_id"] is None and kw["event_word"] is None
    assert kw["responsible_role"] == "accountant"


def test_a_term_keeps_its_percentage_in_basis_points(monkeypatch) -> None:
    said = _kept(monkeypatch, "set_term")
    values = {
        "applies_from": "2026-07-01",
        "due_day": "21",
        "months_after": "1",
        "working_days": "0",
        "day_off": "before",
        "percent": "7.50",
    }
    _ACTIONS["term"].run(_ctx(), uuid4(), values)
    (kw,) = said
    assert (kw["due_day"], kw["months_after"], kw["event_days"]) == (21, 1, None)
    assert kw["rate_basis_points"] == 750 and kw["working_days"] is False


def test_the_commands_refusal_is_what_the_person_reads(monkeypatch) -> None:
    def refuse(db, **kw):
        raise ComplianceRefused("set its rhythm and when it is due first")

    monkeypatch.setattr(calendar, "switch", refuse)
    with pytest.raises(ActionRefused) as told:
        _ACTIONS["switch"].run(_ctx(), uuid4(), {"on": "yes"})
    said = told.value.args[0]
    assert said.default == "set its rhythm and when it is due first"
