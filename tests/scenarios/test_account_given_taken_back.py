"""An account under its own name is given to a customer, the earlier records are
hidden from them, and the account is taken back (D-2239). Each by its button.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_billing.account_gift import open_gift
from dotmac_billing.accounts import open_own_account
from dotmac_billing.models import BillingAccount
from dotmac_kernel.testing.kind_conformance import World

from tests.database_cases.paid_into import company_with_banks
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import OPEN_CUSTOMER
from tests.scenarios.selling import _customer

_RIGHTS = frozenset(
    {
        "billing.account.read",
        "billing.account.create",
        "billing.account.give_customer",
        "billing.account.take_back_customer",
        "billing.account.show_from_gift",
        "billing.terms.record",
        "customers.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_the_earlier_is_hidden_and_the_account_taken_back(cast: Cast) -> None:
    company = company_with_banks(cast)  # the books set the company's currency
    key = company.key
    theirs = Held()
    with cast.staff("setup", frozenset(OPEN_CUSTOMER)) as ctx:
        _customer(ctx, theirs, f"{key}:new")
    with cast.staff("keeper", _RIGHTS) as ctx:
        account = open_own_account(ctx, "Before", None, "prepaid", f"{key}:own")

    def press(action: str, **values: str) -> None:
        with cast.staff("keeper", _RIGHTS) as ctx:
            carry_out(
                ctx,
                BillingAccount,
                action,
                account,
                key=f"{key}:{action}",
                values={"why": "Made up", **values},
            )

    press("give_customer", customer=theirs.ids["customer"], sees_earlier="1")
    press("show_from_gift")
    with cast.staff("keeper", _RIGHTS) as ctx:
        gift = open_gift(ctx.db, ctx.tenant_id, account)
        assert gift is not None and not gift.sees_earlier
    press("take_back_customer")
    with cast.staff("keeper", _RIGHTS) as ctx:
        row = ctx.db.get(BillingAccount, account)
        assert row.customer_id is None and row.holder_name == "Before"
        assert open_gift(ctx.db, ctx.tenant_id, account) is None
