"""Opening a customer's billing account: what is refused before anything is
written. Not run yet."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import accounts
from dotmac_kernel.exceptions import BadRequestError


def test_without_a_company_currency_no_account_is_opened(monkeypatch) -> None:
    monkeypatch.setattr(accounts, "company_currency", lambda db, tenant_id: "")
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(BadRequestError):
        accounts.open_customer_account(ctx, uuid4(), "prepaid", "k")


def test_several_accounts_are_off_until_a_company_says_so() -> None:
    assert accounts.SEVERAL_ACCOUNTS.default is False


def test_accounts_are_on_the_customers_page_with_a_way_to_open_one() -> None:
    from dotmac_billing.customers_link import module as link
    from dotmac_billing.manifest import module

    (relation,) = link.relations
    assert (relation.of, relation.filter, relation.create) == (
        "customer",
        "customer_id",
        "create",
    )
    rights = {spec.code: spec for spec in module.permissions}
    assert "billing.account.create" in rights


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"customer_id": uuid4(), "holder_name": "A Name"},
        {"customer_id": uuid4(), "holder_address": "1 A Street"},
    ],
)
def test_an_account_has_a_customer_or_a_name_never_both(values) -> None:
    from dotmac_billing import account_pages
    from dotmac_kernel.lists import SaidRefusal

    with pytest.raises(SaidRefusal):
        account_pages._open(SimpleNamespace(), uuid4(), values)
