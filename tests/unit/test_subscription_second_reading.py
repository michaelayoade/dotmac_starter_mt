"""The second money reading of 26 December: A, B and the notice of an ending.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from dotmac_subscriptions import charges
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
)
from dotmac_subscriptions.service import FIXED_RATING_POLICY_VERSION

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


_CADENCE = BillingCadence(
    rate_basis=RateBasis.fixed_per_service_period,
    rate_unit=IntervalUnit.month,
    rate_quantity=Decimal(1),
    service_interval_unit=IntervalUnit.month,
    service_interval_count=1,
    invoice_interval_unit=IntervalUnit.month,
    invoice_interval_count=1,
    collection_timing=CollectionTiming.advance,
    alignment=CadenceAlignment.contract_anniversary,
    timezone_name="UTC",
    end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
    proration_policy=ProrationPolicy.actual_calendar_days,
)


def test_a_never_stopped_service_that_ends_is_asked_for_every_month_used(
    monkeypatch,
) -> None:
    """April waits unpaid; it ends on 21 June: May whole, June 20 of 30 days."""
    line_key = uuid.uuid4()
    line = SimpleNamespace(
        tax_category="standard",
        price_includes_tax=False,
        unit_price=Decimal(10000),
        currency="NGN",
        scale=2,
        quantity=Decimal(1),
        discount_amount=Decimal(0),
        discount_until=None,
        add_on=False,
        offer_version_id=uuid.uuid4(),
        offer_version=1,
        description="Home",
        contract_line_key=line_key,
    )
    version = SimpleNamespace(
        id=uuid.uuid4(),
        version=1,
        starts_at=_at(4),
        ends_at=_at(6, 21),
        rating_policy_version=FIXED_RATING_POLICY_VERSION,
    )
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        billing_account_id=uuid.uuid4(),
        counts_from=None,
        count_rule=None,
        setup_price=None,
        setup_due=None,
        held_for_payment=False,
        started_on=date(2026, 4, 1),
        ended_on=date(2026, 6, 21),
        not_charged=None,
    )
    april = SimpleNamespace(
        period_index=None,
        number=1,
        starts_at=_at(4),
        ends_at=_at(5),
        moved_days=0,
        discounted=False,
        contract_line_key=line_key,
    )
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: True)
    patch_charges(monkeypatch, "company_midnight", lambda db, t, day: _at(6, 21))
    patch_charges(monkeypatch, "_versions", lambda *a: [version])
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [line_key])
    patch_charges(monkeypatch, "_asked", lambda *a: [april])
    patch_charges(monkeypatch, "_line", lambda *a: line)
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _CADENCE)
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(state="waiting", ends_at=None),
    )
    db = SimpleNamespace(add=lambda _row: None, flush=lambda: None)
    report = charges.AccountReport()

    asked = charges._later_used(db, TENANT, contract, report, _at(1), True)

    assert [(c.starts_at, c.ends_at) for c in asked] == [
        (_at(5), _at(6)),
        (_at(6), _at(6, 21)),
    ]
    assert [c.price.amount for c in asked] == [
        Decimal("10000.00"),
        Decimal("6666.67"),
    ]
    assert [c.key.source_fact_version for c in asked] == ["2", "3"]
    assert all(c.period_fixed and c.service_ref is None for c in asked)
