"""Writing again to those who didn't answer. New tests from the rules, unrun."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_campaigns import contracts, unanswered
from dotmac_campaigns.contracts import ObservationKind
from dotmac_kernel.testing.stand_ins import stand_in


def _db(rows: list[tuple[object, ...]]) -> SimpleNamespace:
    return SimpleNamespace(execute=lambda _query: SimpleNamespace(all=lambda: rows))


def test_only_those_reached_who_said_nothing_and_agreed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        contracts,
        "TAKEN_IN",
        frozenset({ObservationKind.DELIVERY, ObservationKind.REPLY}),
    )
    quiet, answered, failed, said_no = (uuid4() for _ in range(4))
    rows = [
        (str(quiet), "delivered", None, None, None),
        (str(answered), "delivered", "then", None, None),
        (str(failed), "failed", None, None, None),
        (str(said_no), "accepted", None, None, None),
    ]
    monkeypatch.setattr(
        unanswered,
        "agreed_addresses",
        lambda *a: [(p, "a@example.test") for p in (quiet, answered, failed)],
    )
    found = unanswered.agreed(
        _db(rows),  # type: ignore[arg-type]
        uuid4(),
        "email",
        f"{uuid4()}:answer",
    )
    assert found is not None
    assert [party for party, _ in found.addresses] == [quiet]


def test_unread_is_refused_where_reading_is_not_told(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        contracts,
        "TAKEN_IN",
        frozenset({ObservationKind.DELIVERY, ObservationKind.OPEN}),
    )
    monkeypatch.setattr(
        unanswered, "_channel_of", stand_in(unanswered._channel_of, lambda *a: "email")
    )
    said = f"{uuid4()}:read"
    assert unanswered.agreed(None, uuid4(), "email", said) is None  # type: ignore[arg-type]


def test_with_no_reply_taken_in_nobody_is_said_not_to_have_answered() -> None:
    said = f"{uuid4()}:answer"
    assert unanswered.agreed(None, uuid4(), "email", said) is None  # type: ignore[arg-type]


def test_with_no_opening_taken_in_nobody_is_said_not_to_have_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(unanswered, "says_read", lambda code: True)
    said = f"{uuid4()}:read"
    assert unanswered.agreed(None, uuid4(), "email", said) is None  # type: ignore[arg-type]
