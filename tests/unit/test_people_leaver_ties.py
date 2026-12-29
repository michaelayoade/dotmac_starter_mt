"""What still holds a leaver is shown and stops nobody (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_assets.models  # noqa: F401 - declares its sorts
import dotmac_expenses.models  # noqa: F401 - declares its sorts
import pytest
from dotmac_kernel import party_held
from dotmac_people import handover


def test_only_the_named_sorts_are_ties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    monkeypatch.setattr(
        handover.party_held,
        "tied",
        lambda db, **named: {
            person: [("role", 1), ("cash advance", 1), ("staff loan", 1)]
        },
    )
    assert handover._ties(None, uuid4(), [person]) == {person: [("cash advance", 1)]}


def test_a_tie_is_not_handed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    row = f"{uuid4()}:tie:cash advance"
    monkeypatch.setattr(handover._Reader, "records", lambda self, c, i: {row: {}})
    with pytest.raises(handover.ActionRefused):
        handover._hand_over(SimpleNamespace(), row, {}, None)


def test_every_shown_word_is_a_sort_somebody_declares() -> None:
    # a renamed word would show nothing and say nothing
    declared = {c.said.noun for c in party_held._declared() if c.said is not None}
    assert handover._SHOWN <= declared
