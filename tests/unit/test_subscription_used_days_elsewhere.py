"""Used days of a service another system charges come from its own start and
end, never from an invoice; where they aren't known nothing is said of them.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
APRIL, MAY = date(2027, 4, 1), date(2027, 5, 1)


@pytest.mark.parametrize(
    ("elsewhere", "started", "ended", "said"),
    [
        (False, APRIL, None, None),
        (True, APRIL, None, (APRIL, MAY)),
        (
            True,
            date(2027, 4, 10),
            date(2027, 4, 21),
            (date(2027, 4, 10), date(2027, 4, 20)),
        ),
        (True, None, None, (None, None)),
    ],
    ids=["charged here", "ran through", "started and ended inside", "not known"],
)
def test_the_days_are_the_services_own(
    monkeypatch, elsewhere, started, ended, said
) -> None:
    contract = SimpleNamespace(
        tenant_id=TENANT,
        charged_elsewhere=elsewhere,
        started_on=started,
        ended_on=ended,
    )
    patch_charges(monkeypatch, "contract_of", lambda *a: uuid.uuid4())
    db = SimpleNamespace(get=lambda *a: contract)

    assert charges.elsewhere_days(db, TENANT, object(), APRIL, MAY) == said
