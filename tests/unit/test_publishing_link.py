"""The integrator's side of a post: its own record of the send, who may send it
again, and what a late answer changes. Stand-ins for the rows; no database."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import (
    operations,
    outcome_told,
    publishing_link,
    retention,
)
from dotmac_integration.outstanding import NOT_SENT
from dotmac_publishing import waiting
from dotmac_publishing.lifecycle import TransitionError

_DB = SimpleNamespace(
    flush=lambda: None,
    refresh=lambda *a, **k: None,
    begin_nested=nullcontext,
)


def test_a_post_is_sent_again_only_by_its_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        outcome_told,
        "_of",
        lambda kind: [outcome_told.Answers(lambda *a: None, owner_repeats=True)],
    )
    monkeypatch.setattr(operations, "scope_of", lambda row: uuid4())
    monkeypatch.setattr(retention, "is_delivery_redacted", lambda row: False)
    delivery = SimpleNamespace(
        event_type=publishing_link.EVENT, state="dead_letter", error_code="refused"
    )
    with pytest.raises(operations.NotRepairable, match="where it was made"):
        operations.replay_delivery(_DB, delivery, reason="made up")
    assert delivery.state == "dead_letter"


def test_an_owner_that_fails_does_not_take_the_record_with_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails(*_: Any) -> None:
        raise RuntimeError("made up")

    monkeypatch.setattr(outcome_told, "_of", lambda kind: [outcome_told.Answers(fails)])
    outcome_told.told(_DB, SimpleNamespace(id=1, event_type="x"), None)


def _row(state: str, error: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), state=state, error_code=error)


def _close(monkeypatch: pytest.MonkeyPatch, row: Any, published: bool) -> bool:
    monkeypatch.setattr(publishing_link, "_sent", lambda *a: row)
    monkeypatch.setattr(publishing_link, "record_operation", lambda *a, **k: None)
    return publishing_link.close(_DB, uuid4(), uuid4(), published, uuid4())


@pytest.mark.parametrize(
    ("state", "published", "ends", "error"),
    [
        ("reconciliation_required", True, "delivered", None),
        ("reconciliation_required", False, "dead_letter", NOT_SENT),
        ("pending", False, "dead_letter", NOT_SENT),
        ("dead_letter", False, "dead_letter", NOT_SENT),
        ("delivered", False, "delivered", None),
    ],
)
def test_a_persons_word_closes_the_old_send(
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    published: bool,
    ends: str,
    error: str | None,
) -> None:
    row = _row(state)
    assert _close(monkeypatch, row, published)
    assert (row.state, row.error_code) == (ends, error)


def test_one_being_sent_is_not_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row("in_flight")
    assert not _close(monkeypatch, row, False)
    assert not publishing_link.take_back(_DB, uuid4(), uuid4())
    assert row.state == "in_flight"


@pytest.mark.parametrize(
    ("state", "taken"),
    [("pending", True), ("retryable", True), ("reconciliation_required", False)],
)
def test_only_what_the_connection_has_not_had_is_taken_back(
    monkeypatch: pytest.MonkeyPatch, state: str, taken: bool
) -> None:
    row = _row(state)
    monkeypatch.setattr(publishing_link, "_sent", lambda *a: row)
    monkeypatch.setattr(publishing_link, "record_operation", lambda *a, **k: None)
    assert publishing_link.take_back(_DB, uuid4(), uuid4()) is taken
    assert row.error_code == (NOT_SENT if taken else None)


def test_a_late_post_is_not_handed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(publishing_link, "still_due", lambda *a: False)
    monkeypatch.setattr(
        publishing_link,
        "enqueue_delivery",
        lambda *a, **k: pytest.fail("a late post left"),
    )
    event = SimpleNamespace(
        tenant_id=uuid4(), payload={"publication_attempt_id": str(uuid4())}
    )
    publishing_link.hand_over(event, _DB)


def test_late_is_more_than_the_set_hours(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(waiting, "resolve", lambda *a, **k: 24)
    now = datetime.now(UTC)
    assert not waiting._late(None, uuid4(), now - timedelta(hours=23), now)
    assert waiting._late(None, uuid4(), now - timedelta(hours=25), now)
    first = SimpleNamespace(attempt_number=1, requested_at=now)
    again = SimpleNamespace(attempt_number=2, requested_at=now)
    release = SimpleNamespace(requested_for=now - timedelta(days=3))
    assert waiting._since(first, release) == release.requested_for
    assert waiting._since(again, release) == now


def _heard(monkeypatch: pytest.MonkeyPatch, attempts: int, record: Any) -> None:
    connection = uuid4()
    answers = iter([publishing_link.CAPABILITY_ID, str(connection)])
    db = SimpleNamespace(scalar=lambda q: next(answers))
    delivery = SimpleNamespace(
        id=7,
        state="dead_letter",
        attempt_count=attempts,
        tenant_id=uuid4(),
        capability_binding_id=uuid4(),
        installation_id=connection,
        payload_json={"publication_attempt_id": str(uuid4())},
    )
    monkeypatch.setattr(publishing_link.service, "record_delivery_observation", record)
    publishing_link.heard(db, delivery, SimpleNamespace(error_code="refused"))


def test_a_second_failure_is_its_own_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def record(db: Any, **said: Any) -> None:
        seen.append(said["command"].receipt_ref)

    _heard(monkeypatch, 1, record)
    _heard(monkeypatch, 2, record)
    assert len(set(seen)) == 2


def test_an_answer_after_a_person_settled_it_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def record(db: Any, **said: Any) -> None:
        raise TransitionError("made up")

    _heard(monkeypatch, 1, record)
