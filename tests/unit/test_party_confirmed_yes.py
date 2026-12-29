"""A confirmed yes is written on the asked person's own contact way only, and a
"no" on any record wins. New tests, unrun."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_party import directory
from dotmac_party.contracts import ContactConsentStatus

_ADDRESS = "made.up@example.test"


def _point(party: Any, status: ContactConsentStatus, active: bool = True) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        party_id=party,
        channel_type="email",
        consent_status=status.value,
        is_active=active,
    )


def _agree(monkeypatch: pytest.MonkeyPatch, party: Any, points: list[Any]) -> list[Any]:
    written: list[Any] = []
    monkeypatch.setattr(
        directory,
        "set_contact_consent",
        lambda *a, **k: written.append(k["contact_point_id"]),
    )
    db = SimpleNamespace(scalars=lambda _q: SimpleNamespace(all=lambda: points))
    directory.agree_to_marketing(
        db,  # type: ignore[arg-type]
        uuid4(),
        "email",
        _ADDRESS,
        party_id=party,
        source="test",
        at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return written


def test_only_the_asked_person_s_record_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, other = uuid4(), uuid4()
    mine = _point(asked, ContactConsentStatus.UNKNOWN)
    theirs = _point(other, ContactConsentStatus.UNKNOWN)
    assert _agree(monkeypatch, asked, [mine, theirs]) == [mine.id]


@pytest.mark.parametrize("active", [True, False])
def test_another_record_s_no_wins(
    monkeypatch: pytest.MonkeyPatch, active: bool
) -> None:
    asked = uuid4()
    points = [
        _point(asked, ContactConsentStatus.UNKNOWN),
        _point(uuid4(), ContactConsentStatus.OPTED_OUT, active),
    ]
    assert _agree(monkeypatch, asked, points) == []
