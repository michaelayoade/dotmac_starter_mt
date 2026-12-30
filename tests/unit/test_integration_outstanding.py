"""A connector removed or changed while a send waits: nothing is lost, and the
reason is on the row."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import outstanding
from dotmac_integration.dispatch import DispatchUnavailable, _timed_out
from dotmac_integration.retry import Outcome, OutcomeStatus


def test_each_reason_has_its_own_word():
    assert len(set(outstanding.HELD_CODES)) == len(outstanding.HELD_CODES)
    assert DispatchUnavailable("gone").code in outstanding.HELD_CODES
    assert DispatchUnavailable("gone", code="connector_missing").code == (
        "connector_missing"
    )


def test_a_time_out_is_told_apart():
    class ReadTimeout(Exception):
        pass

    assert _timed_out(TimeoutError()) and _timed_out(ReadTimeout())
    assert not _timed_out(RuntimeError("timeout"))


def test_an_unreadable_answer_keeps_the_other_sides_reference(monkeypatch):
    seen = []

    def settle(db, delivery, outcome, **_):
        seen.append(outcome)
        if outcome.status is OutcomeStatus.SUCCEEDED:
            raise outstanding.CapabilityPayloadRejected("not the contract")
        return SimpleNamespace(state="reconciliation_required")

    monkeypatch.setattr(outstanding, "settle", settle)
    answer = Outcome(status=OutcomeStatus.SUCCEEDED, provider_reference="ref-1")

    outstanding.settle_answer(None, None, answer, prepared=None, policy=None)

    assert [(o.error_code, o.provider_reference) for o in seen][-1] == (
        "malformed_answer",
        "ref-1",
    )


@pytest.mark.parametrize(("kept", "told"), [(None, True), ("connection_off", False)])
def test_a_person_is_told_once_for_each_reason(kept, told):
    binding = uuid4()
    written = []

    class Db:
        def execute(self, statement):
            written.append(statement)
            row = SimpleNamespace(error_code=kept, capability_binding_id=binding)
            return SimpleNamespace(first=lambda: row)

    found = outstanding.hold(
        Db(), uuid4(), uuid4(), "connection_off", wait=timedelta(minutes=5)
    )

    assert found == (binding if told else None)
    assert len(written) == 2


@pytest.mark.parametrize(
    ("state", "code"),
    [("pending", None), ("delivered", "connector_missing"), ("in_flight", None)],
)
def test_only_a_held_send_can_be_closed_unsent(state, code):
    row = SimpleNamespace(state=state, error_code=code)

    class Found(tuple):
        switched = "enabled"

    class Db:
        def execute(self, _statement):
            return SimpleNamespace(first=lambda: Found((row,)))

    connection = SimpleNamespace(tenant_id=uuid4(), id=uuid4(), state="enabled")

    with pytest.raises(outstanding.NotHeld):
        outstanding.dont_send(
            Db(), connection, uuid4(), reason="old", actor_party_id=uuid4()
        )
    assert row.state == state


def test_every_waiting_send_of_a_connection_is_closed_at_once(monkeypatch):
    found, closed = [uuid4(), uuid4()], []

    class Db:
        def scalars(self, _statement):
            return SimpleNamespace(all=lambda: found)

    monkeypatch.setattr(
        outstanding,
        "dont_send",
        lambda _db, _installation, delivery_id, **_: closed.append(delivery_id),
    )
    connection = SimpleNamespace(tenant_id=uuid4(), id=uuid4(), state="disabled")
    for name in ("_held_messages", "_tellings"):
        monkeypatch.setattr(outstanding, name, lambda *_: [])
    Db.flush = lambda self: None

    count = outstanding.dont_send_all(
        Db(), connection, reason="old", actor_party_id=uuid4()
    )

    assert (count, closed) == (2, found)
