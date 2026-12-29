"""D-874: a change at once inside a paid prepaid period. 16,000 a period asked
for April, of which a credited change to a cheaper plan left 10,000 paid; on the
11th back up to 16,000: 6,000 more for 20 of 30 days, 4,000.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import charges, plan_change


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


@pytest.mark.parametrize(
    ("rate", "left", "due"),
    [(10000, 10000, 4000), (16000, 10000, 4000), (16000, 16000, 0)],
    ids=["as paid", "after a credited downgrade", "still paid at the dearer"],
)
def test_the_difference_is_over_what_still_stands_paid(
    monkeypatch, rate, left, due
) -> None:
    line = SimpleNamespace(
        add_on=False,
        contract_line_key=uuid.uuid4(),
        product_link_ref="",
        offer_version_id=uuid.uuid4(),
        offer_version=1,
        currency="NGN",
        unit_price=Decimal(10000),
        scale=2,
        quantity=1,
        discount_amount=Decimal(0),
    )
    contract = SimpleNamespace(
        status="active", customer_id=None, count_rule=None, started_on=None
    )
    version = SimpleNamespace(
        id=uuid.uuid4(), starts_at=_at(3), collection_timing="advance"
    )
    plan = SimpleNamespace(id=uuid.uuid4(), status="published")
    # the last answer: no credit is waiting to be booked (D-903)
    found = iter([contract, version, None, plan, False, None])
    db = SimpleNamespace(
        scalar=lambda *a: next(found),
        scalars=lambda *a: SimpleNamespace(all=lambda: [line]),
    )
    last = SimpleNamespace(period_index=None, moved_days=0, number=1, discounted=False)
    offered = SimpleNamespace(id=uuid.uuid4(), version=2)
    price = SimpleNamespace(amount=Decimal(16000), currency="NGN", scale=2)
    amounts = iter([Decimal(10000), Decimal(16000)])
    # D-726 reads the line that holds; no upgrade lapsed here. That function
    # comes with build/subscriptions-d725: until both have joined it isn't there
    monkeypatch.setattr(
        plan_change, "held_instead", lambda db, t, held: held, raising=False
    )
    for name, value in (
        ("refusal", None),
        ("_within_limits", None),
        ("_leaves_family", False),
        ("_published_price", (offered, price)),
        ("_carried", Decimal(0)),
        ("_asked", [last]),
        ("_cadence_from", None),
        ("counting_start", _at(3)),
        ("period_containing", (0, None)),
        ("billed_ahead", False),
        (
            "line_state",
            SimpleNamespace(state="paid", starts_at=_at(4), ends_at=_at(5)),
        ),
        (
            "paid_parts",
            [charges._Part("april", Decimal(rate), Decimal(left), 0)],
        ),
    ):
        monkeypatch.setattr(plan_change, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(
        plan_change,
        "_period_price",
        stand_in(plan_change._period_price, lambda *a: next(amounts)),
    )
    monkeypatch.setattr(plan_change, "company_day", lambda db, t, m: m.date())
    planned = plan_change._planned(
        db,
        uuid.uuid4(),
        uuid.uuid4(),
        "fast",
        at_once=True,
        now=_at(4, 11),
        may_leave_family=True,
    )
    assert planned.said.due_now == Decimal(due)
