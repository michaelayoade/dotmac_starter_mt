"""The arrangement portal's account choice, with ``money_flows_customers`` and
without it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_money_flows import arrangement_portal as portal


@pytest.mark.parametrize(
    ("names", "said"),
    [
        (SimpleNamespace(said=lambda db, tenant, who: "Ada (C-1)"), "Ada (C-1), NGN"),
        (None, "1, NGN"),
    ],
)
def test_an_account_is_offered_with_and_without_who_says_names(
    monkeypatch: pytest.MonkeyPatch, names: object, said: str
) -> None:
    account = uuid4()
    monkeypatch.setattr(portal, "accounts_of", lambda *a: "source")
    monkeypatch.setattr(
        portal,
        "accounts_of_customer",
        stand_in(portal.accounts_of_customer, lambda *a, **k: (account,)),
    )
    monkeypatch.setattr(
        portal,
        "account_brief",
        stand_in(
            portal.account_brief,
            lambda *a, **k: SimpleNamespace(id=account, currency="NGN"),
        ),
    )
    monkeypatch.setattr(portal, "_names", lambda: names)
    ctx = SimpleNamespace(
        audience=CUSTOMER,
        actor_id=str(uuid4()),
        tenant_id=uuid4(),
        db=SimpleNamespace(
            scalars=lambda source: SimpleNamespace(all=lambda: [uuid4()])
        ),
    )
    assert portal.own_billing_accounts(ctx) == ((str(account), said),)
