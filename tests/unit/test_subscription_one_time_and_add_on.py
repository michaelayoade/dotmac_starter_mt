"""A one-time price and an add-on, as they are charged. 10,000 a period.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _setup(monkeypatch, *, dated: bool):
    line = SimpleNamespace(
        tax_category="standard",
        price_includes_tax=False,
        scale=2,
        description="Home",
        contract_line_key=uuid.uuid4(),
        offer_version_id=uuid.uuid4(),
    )
    version = SimpleNamespace(id=uuid.uuid4(), version=1, currency="NGN")
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        billing_account_id=uuid.uuid4(),
        setup_price=Decimal(50000),
        setup_due=datetime(2026, 4, 1, tzinfo=UTC),
        setup_dated=dated,
    )
    patch_charges(monkeypatch, "_versions", lambda *a: [version])
    db = SimpleNamespace(scalars=lambda _q: SimpleNamespace(one_or_none=lambda: line))
    return charges._setup_charge(db, TENANT, contract)


def test_the_one_time_price_is_charged_under_the_services_own_key(monkeypatch):
    charge = _setup(monkeypatch, dated=False)
    assert charge.kind == "one_off"
    assert charge.price.amount == Decimal("50000.00")
    assert charge.key.source_fact_version == "setup"
    # prepaid: no dates, and it never turns the service off
    assert (charge.starts_at, charge.ends_at, charge.service_ref) == (None,) * 3


def test_billed_after_use_it_says_the_day_it_was_asked(monkeypatch):
    charge = _setup(monkeypatch, dated=True)
    assert charge.period_fixed
    assert charge.ends_at - charge.starts_at == (
        datetime(2026, 4, 2, tzinfo=UTC) - datetime(2026, 4, 1, tzinfo=UTC)
    )


def test_nothing_waiting_for_an_add_on_turns_the_service_off() -> None:
    assert not charges.may_stop_asking(
        None,
        TENANT,
        charges.RatedChargeKeyV1("subscriptions", "x", str(uuid.uuid4()), "setup"),
    )
