"""A closing statement names what was not billed (D-1903). Written new, not run.

Stand-ins: no database."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_subscriptions import final_bill
from dotmac_subscriptions.charged import charges

ACCOUNT = uuid4()


def test_the_closing_part_says_what_would_be_left_out(monkeypatch) -> None:
    def found(ctx, account, *, saving, blocking):
        assert saving is False
        blocking.append(("Fibre 20", "has no VAT category: invoice it by hand"))
        return []

    monkeypatch.setattr(final_bill, "final_charges", found)
    monkeypatch.setattr(final_bill, "charged_here", lambda: True)
    assert final_bill.FINAL_BILL.still_waiting(SimpleNamespace(), ACCOUNT) == [
        "Fibre 20: has no VAT category: invoice it by hand"
    ]


@pytest.mark.parametrize(
    ("state", "named"),
    [("waiting", True), ("needs_a_look", True), ("taken_back", False), (None, False)],
)
def test_a_waiting_charge_is_named_by_money_flows(state, named) -> None:
    said = None if state is None else SimpleNamespace(state=state)
    assert charges._named_nowhere(said) is not named


@pytest.mark.parametrize(
    "why",
    [
        "has no VAT category",
        "older than the days a run looks back",
        "has days nobody charged: ask them or leave them",
        "Last day charged elsewhere not said",
        "was not billed and nobody said what happens",
    ],
)
def test_every_refusal_says_its_road(why) -> None:
    [(_, said)] = charges._with_road([("A service", why)])
    assert said.startswith(f"{why}: ")
