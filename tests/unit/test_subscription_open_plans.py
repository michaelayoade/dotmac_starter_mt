"""Which plans a customer may pick. Not run: testing is off."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import open_to

TENANT, PLAN, ME, OTHER, RESELLER = (uuid.uuid4() for _ in range(5))


def _plan(**over):
    said = {
        "id": PLAN,
        "tenant_id": TENANT,
        "status": "published",
        "is_add_on": False,
        "customers_may_choose": True,
    }
    return SimpleNamespace(**{**said, **over})


def _db(names=()):
    return SimpleNamespace(
        scalar=lambda _query: uuid.uuid4(),  # a version on sale
        scalars=lambda _query: SimpleNamespace(all=lambda: list(names)),
    )


def _named(customer=None, reseller=None):
    return SimpleNamespace(customer_id=customer, reseller_id=reseller, active=True)


@pytest.fixture(autouse=True)
def _sold_everywhere(monkeypatch) -> None:
    monkeypatch.setattr(open_to, "refusal", stand_in(open_to.refusal, lambda *_: None))
    monkeypatch.setattr(open_to, "_OF", [lambda *_: RESELLER])


@pytest.mark.parametrize(
    ("plan", "names", "customer", "open_"),
    [
        ({}, (), ME, True),
        ({"customers_may_choose": False}, (), ME, False),
        ({"is_add_on": True}, (), ME, False),
        ({"status": "draft"}, (), ME, False),
        ({}, (_named(customer=OTHER),), ME, False),
        ({}, (_named(customer=ME),), ME, True),
        ({}, (_named(reseller=RESELLER),), ME, True),
        ({}, (_named(customer=ME),), None, False),
    ],
)
def test_a_plan_is_open_only_to_whom_it_says(plan, names, customer, open_) -> None:
    found = open_to.closed_to(_db(names), TENANT, _plan(**plan), customer)
    assert (found is None) is open_


def test_staff_need_no_tick() -> None:
    plan = _plan(customers_may_choose=False)
    assert open_to.closed_to(_db(), TENANT, plan, ME, by_customer=False) is None


def test_a_list_with_every_name_switched_off_is_open_to_nobody() -> None:
    gone = SimpleNamespace(customer_id=ME, reseller_id=None, active=False)
    for who in (ME, OTHER, None):
        assert open_to.closed_to(_db((gone,)), TENANT, _plan(), who) is not None
