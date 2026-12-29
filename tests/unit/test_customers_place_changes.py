"""A change of place waits or applies as set, and its figures make sense.
Written new, not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_customers import addresses, place_changes
from dotmac_customers.contracts import Conflict
from dotmac_kernel.lists import ActionRefused


@pytest.mark.parametrize(
    ("source", "expected"),
    [("staff", False), ("customer", True), ("technician", True)],
)
def test_who_waits_until_an_administrator_says_otherwise(
    monkeypatch: pytest.MonkeyPatch, source: str, expected: bool
) -> None:
    monkeypatch.setattr(place_changes, "resolve_value", lambda *a, **k: None)
    assert place_changes.waits(None, uuid4(), source) is expected  # type: ignore[arg-type]


def test_a_position_copied_from_a_phone_is_read() -> None:
    assert place_changes.map_point("6.524400, 3.379200") == (
        Decimal("6.524400"),
        Decimal("3.379200"),
    )
    assert place_changes.map_point("  ") == (None, None)


@pytest.mark.parametrize(
    "said", ["6.5", "north, east", "91, 3", "6, 181", "0, 0", "nan, 3", "1 2 3"]
)
def test_what_is_no_point_is_refused(said: str) -> None:
    with pytest.raises(ActionRefused):
        place_changes.map_point(said)


def test_a_pin_has_both_figures() -> None:
    with pytest.raises(Conflict):
        addresses.check_pin(Decimal("6.5"), None)
    addresses.check_pin(None, None)


def test_how_far_a_pin_moved() -> None:
    here = (Decimal("6.5"), Decimal("3.3"))
    north = (Decimal("6.51"), Decimal("3.3"))
    assert 1100 < place_changes.metres(here, north) < 1120


def test_a_customer_sees_their_own_proposals_only_and_starts_switched_off() -> None:
    kind = place_changes.CustomerPlaceChange.__kind__
    said = next(s for s in kind.shown if s.audience == "customer")
    assert dict(said.only) == {"source": ("customer",)}
    assert said.starts_on == ()
    assert [words for _, words in said.switches] == [("create",)]


@pytest.mark.parametrize(
    ("changed", "kept"),
    [
        ({"latitude": None, "longitude": None, "unpin": True}, {"unpin": True}),
        (
            {"latitude": Decimal("6.5"), "longitude": Decimal("3.4")},
            {"latitude": Decimal("6.5"), "longitude": Decimal("3.4")},
        ),
    ],
)
def test_a_pin_proposed_by_staff_is_kept_whole(
    monkeypatch: pytest.MonkeyPatch, changed: dict, kept: dict
) -> None:
    now = SimpleNamespace(
        id=uuid4(),
        account_id=uuid4(),
        latitude=Decimal("6.5"),
        longitude=Decimal("3.3"),
    )
    monkeypatch.setattr(place_changes, "_address", lambda *a: now)
    added: list = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    place_changes.propose_by_staff(db, uuid4(), uuid4(), now.id, **changed)  # type: ignore[arg-type]
    (row,) = added
    for name in ("latitude", "longitude"):
        assert getattr(row, name) == kept.get(name)
    assert bool(row.unpin) is bool(kept.get("unpin"))
