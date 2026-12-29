"""Nothing recorded is no answer, never "fine", and a customer reads fixed
sentences only. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_access import connection_facts as sessions
from dotmac_network_assurance import connection_facts as work
from dotmac_network_observability import connection_facts as devices
from dotmac_pon_access import connection_facts as signal
from dotmac_services import connection

_NOTHING = SimpleNamespace(
    execute=lambda *a: SimpleNamespace(first=lambda: None, all=lambda: [])
)


@pytest.mark.parametrize("module", [sessions, devices, signal])
def test_nothing_recorded_says_nothing(module) -> None:
    assert not module.facts(
        _NOTHING,
        uuid4(),
        service_id=uuid4(),
        refs=(),
        own_refs=(),
        now=datetime.now(UTC),
        quiet_minutes=60,
    )


_STAFF_WORDS = "olt-7 at 192.0.2.7 for another customer"
_TOLD = [
    ("session", "good"),
    ("session", "bad"),
    ("session", "unknown"),
    ("signal", "good"),
    ("signal", "bad"),
    ("signal", "unknown"),
    ("device", "good"),
    ("device", "bad"),
    ("maintenance", "bad"),
]


def _lines(monkeypatch, code, state, *, staff, holds=False):
    fact = {"code": code, "state": state, "words": _STAFF_WORDS, "at": None}
    monkeypatch.setattr(connection, "facts", lambda *a: [fact])
    monkeypatch.setattr(
        connection, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    said = connection.lines(None, uuid4(), None, staff=staff, holds=lambda right: holds)
    return dict(said)


@pytest.mark.parametrize(("code", "state"), _TOLD)
def test_a_customer_reads_the_fixed_sentence_only(monkeypatch, code, state) -> None:
    said = _lines(monkeypatch, code, state, staff=False)
    assert said[code] == connection._CUSTOMER_SAYS[(code, state)]
    assert all(_STAFF_WORDS not in line for line in said.values())


def test_what_network_modules_do_not_say_is_not_told(monkeypatch) -> None:
    said = _lines(monkeypatch, "device", "odd", staff=False)
    assert "device" not in said


def test_planned_work_is_named_to_staff_only_with_the_right(monkeypatch) -> None:
    without = _lines(monkeypatch, "maintenance", "bad", staff=True)
    allowed = _lines(monkeypatch, "maintenance", "bad", staff=True, holds=True)
    assert _STAFF_WORDS not in without["maintenance"]
    assert allowed["maintenance"] == _STAFF_WORDS


def test_no_planned_work_is_no_line() -> None:
    nothing = SimpleNamespace(scalars=lambda *a: [])
    assert not work.facts(
        nothing,
        uuid4(),
        service_id=uuid4(),
        refs=(),
        own_refs=(),
        now=datetime.now(UTC),
        quiet_minutes=60,
    )


@pytest.mark.parametrize(("other", "own"), [(None, ["ont-1"]), (uuid4(), [])])
def test_only_a_device_of_this_one_service_speaks(other, own) -> None:
    db = SimpleNamespace(scalar=lambda *a: other)
    row = SimpleNamespace(id=uuid4(), device_ref="ont-1")
    assert connection._own_refs(db, uuid4(), row) == own


def test_shared_equipment_is_not_asked_about() -> None:
    asked = []

    def execute(statement):
        asked.append(statement.compile().params)
        return SimpleNamespace(all=lambda: [])

    devices.facts(
        SimpleNamespace(execute=execute),
        uuid4(),
        service_id=uuid4(),
        refs=("ont-1", "olt-1"),
        own_refs=("ont-1",),
        now=datetime.now(UTC),
        quiet_minutes=60,
    )
    assert "olt-1" not in str(asked)
