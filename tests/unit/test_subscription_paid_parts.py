"""What was paid for one period, from the money reading's table: 10,000 to
16,000 a period. `paid_parts` itself, not a level handed in.

Not run: testing is off."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _change(old: int, new: int, *, credited: bool = False, state: str = "applied"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        old_price=Decimal(old),
        new_price=Decimal(new),
        credited=credited,
        state=state,
        days_moved=0,
        asked_again=[],
        asked_spans=[],
        closed=False,
    )


def _paid(monkeypatch, changes, *, before=None, free=False):
    # no invoice of a difference has anything gone back
    patch_charges(monkeypatch, "charge_state", lambda *a: None)
    db = SimpleNamespace(scalars=lambda _q: SimpleNamespace(all=lambda: changes))
    patch_charges(monkeypatch, "_price_of", lambda *a: Decimal(10000))
    row = SimpleNamespace(contract_line_key=uuid.uuid4(), number=1, again=0, free=free)
    parts = charges.paid_parts(db, TENANT, row, before=before)
    return [part.left for part in parts], sum(part.left for part in parts)


@pytest.mark.parametrize(
    ("changes", "paid"),
    [
        # up on the 11th: 16,000 is paid for
        ([_change(10000, 16000)], 16000),
        # down without credit: still 16,000 paid
        ([_change(10000, 16000), _change(16000, 10000)], 16000),
        # down with credit: 10,000 again, so going up is asked once more
        ([_change(10000, 16000), _change(16000, 10000, credited=True)], 10000),
        # up twice
        ([_change(10000, 16000), _change(16000, 19000)], 19000),
        # up, then down to 6,000 with credit
        ([_change(10000, 16000), _change(16000, 6000, credited=True)], 6000),
        # an upgrade that lapsed paid nothing
        ([_change(10000, 16000, state="lapsed")], 10000),
    ],
)
def test_what_is_paid_for_the_period(monkeypatch, changes, paid) -> None:
    # `before` a change that is not there: all of them, at the period's price
    left, total = _paid(monkeypatch, changes, before=uuid.uuid4())
    assert total == paid, left


def test_a_smaller_price_comes_off_the_newest_invoice_first(monkeypatch) -> None:
    left, _ = _paid(
        monkeypatch,
        [_change(10000, 16000), _change(16000, 6000, credited=True)],
    )
    assert left == [Decimal(6000), Decimal(0)]
