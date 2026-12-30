"""What must hold for shared and scheduled reports: a role opens a report, never
data the person may not see, and only who can read it now is told."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_reporting import figures, sending

OWNER, OTHER = uuid.uuid4(), uuid.uuid4()


def _view(*, shared: bool = False, roles: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        owner_id=OWNER,
        shared=shared,
        shared_roles=roles or [],
        shape={"dataset": "a.b"},
    )


@pytest.mark.parametrize(
    ("view", "held", "seen"),
    [
        (_view(), {"finance"}, False),
        (_view(shared=True), set(), True),
        (_view(roles=["finance"]), {"finance"}, True),
        (_view(roles=["finance"]), {"sales"}, False),
    ],
)
def test_who_sees_a_saved_report(view, held: set[str], seen: bool) -> None:
    assert figures.visible_to(view, OTHER, frozenset(held)) is seen
    assert figures.visible_to(view, OWNER, frozenset()) is True


@pytest.mark.parametrize(
    ("rights", "told"),
    [
        ({figures.READ, "a.read"}, True),
        ({figures.READ}, False),
        ({"a.read"}, False),
        (None, False),  # account gone or switched off
    ],
)
def test_only_who_may_read_it_now_is_told(
    monkeypatch: pytest.MonkeyPatch, rights: set[str] | None, told: bool
) -> None:
    viewer = None if rights is None else SimpleNamespace(holds=rights.__contains__)
    monkeypatch.setattr(
        sending.access,
        "signed_in_viewer",
        stand_in(sending.access.signed_in_viewer, lambda *a: viewer),
    )
    monkeypatch.setattr(
        sending, "find_dataset", lambda _: SimpleNamespace(permission="a.read")
    )
    monkeypatch.setattr(figures, "roles_of", lambda *a: frozenset())
    assert sending._may_read(None, None, _view(shared=True), OTHER) is told


def test_the_message_carries_no_figure() -> None:
    assert sending.VIEW_DUE.variables == ("name", "address")
    assert sending.VIEW_DUE.must_check is True


@pytest.mark.parametrize(
    ("cadence", "day", "after", "expected"),
    [
        ("daily", 0, date(2026, 1, 31), date(2026, 2, 1)),
        ("weekly", 0, date(2026, 3, 2), date(2026, 3, 9)),
        ("monthly", 28, date(2026, 12, 28), date(2027, 1, 28)),
        ("monthly", 5, date(2026, 3, 4), date(2026, 3, 5)),
    ],
)
def test_the_next_day_it_falls_on(
    cadence: str, day: int, after: date, expected: date
) -> None:
    assert sending.next_day(cadence, day, after) == expected
