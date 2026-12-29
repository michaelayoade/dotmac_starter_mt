"""Used days count from the day the service was in use. By hand, 3,000.00 for a
period of 30 days (1 April to 1 May), 100.00 a day:

    bounces before installation, never installed      0.00
    installed on 11 April, all given back on 21 April  1,000.00 (ten days)
    installed with the sale, given back on 21 April    2,000.00 (twenty days)
    a service without installation                     2,000.00

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing.money_back import NEVER_IN_USE, paid_time
from dotmac_money_flows.contracts import RatedChargeKeyV1
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges


def _april(day: int) -> datetime:
    return datetime(2026, 4, day, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("in_use_from", "given_back", "unpaid"),
    [
        (NEVER_IN_USE, _april(10), "0.00"),
        (date(2026, 4, 11), _april(21), "1000.00"),
        (date(2026, 4, 1), _april(21), "2000.00"),
        (date.min, _april(21), "2000.00"),
        (None, _april(21), "2000.00"),  # the owner says nothing
        (date(2026, 4, 25), _april(21), "0.00"),
    ],
)
def test_used_days_of_a_period(in_use_from, given_back, unpaid) -> None:
    paid_until, used = paid_time(
        total=Decimal("3000.00"),
        still_paid=Decimal(0),
        starts_at=_april(1),
        ends_at=datetime(2026, 5, 1, 12, tzinfo=UTC),
        at=given_back,
        zone="UTC",
        minor_units=2,
        in_use_from=in_use_from,
    )
    assert used == Decimal(unpaid)
    assert paid_until == _april(1)  # paid until is as before


@pytest.mark.parametrize(
    ("rule", "started_on", "said"),
    [
        ("works", None, None),
        ("works", date(2026, 4, 11), date(2026, 4, 11)),
        (None, None, date.min),
    ],
)
def test_what_subscriptions_answers(monkeypatch, rule, started_on, said) -> None:
    tenant = uuid4()
    contract = SimpleNamespace(tenant_id=tenant, count_rule=rule, started_on=started_on)
    db = SimpleNamespace(get=lambda model, key: contract)
    patch_charges(
        monkeypatch, "_asked", lambda *a: [SimpleNamespace(contract_id=uuid4())]
    )
    key = RatedChargeKeyV1(
        charges.SOURCE_SYSTEM, charges.SOURCE_KIND, str(uuid4()), "1"
    )
    assert charges.in_use_from(db, tenant, key) == said
