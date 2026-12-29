"""The claim's page votes by the shared decision, with what it showed."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_expenses import web
from starlette.datastructures import FormData


def test_the_page_says_what_was_seen_with_what_is_allowed() -> None:
    line = SimpleNamespace(id=uuid.uuid4())
    claim = SimpleNamespace(id=uuid.uuid4(), lines=[line])
    form = FormData(
        {
            f"seen_{line.id}": "100.00",
            f"amount_{line.id}": "60.00",
            f"why_{line.id}": "no receipt for the rest",
            "run": str(uuid.uuid4()),
            "digest": "d",
            "position": "1",
        }
    )
    item = SimpleNamespace(on_behalf_of=None)

    ballot = web._claim_ballot(form, item, claim, uuid.uuid4(), uuid.uuid4())

    (lowered,) = ballot.lowered
    assert (lowered.seen, lowered.amount) == (Decimal("100.00"), Decimal("60.00"))
    assert ballot.subject_id == str(claim.id)


@pytest.mark.parametrize(("amount", "stands"), [("100", True), ("60.00", False)])
def test_an_advance_left_as_shown_is_not_lowered(amount: str, stands: bool) -> None:
    form = FormData({"amount": amount, "seen": "100.00"})

    assert web._as_shown(form) is stands
