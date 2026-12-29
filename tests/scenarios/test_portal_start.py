"""The customer's start page: a debt is shown once, money on the account is one
figure, and nobody else's records stand on it.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import own_payments

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, seen
from tests.scenarios.portal_person import person_of_two, start_page
from tests.scenarios.roles import RECEIVE, SETUP, of
from tests.scenarios.selling import _pay


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _party(cast: Cast, held: Held) -> UUID:
    with cast.staff("setup", SETUP) as ctx:
        return ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id


def _account_facts(ctx, held: Held) -> dict[str, str]:  # type: ignore[no-untyped-def]
    found = seen(ctx, "billing_account", held.ids["account_of_customer"])
    assert found is not None, "they don't see their own account"
    return dict(found)


def test_an_unpaid_invoice_waits_once(cast: Cast) -> None:
    held = Held()
    invoiced(cast, held, f"walk:{held.run}", "postpaid")
    with cast.outside("customer", _party(cast, held)) as ctx:
        page = start_page(ctx)
        words = [line for line, _ in page["waiting"]]
        assert len(words) == 1, words  # the invoice, not the account too
        assert TOTAL in words[0].replace(",", "")
        assert page["totals"] == []  # one amount needs no total
        # no bank details while paying by transfer is off
        assert not _account_facts(ctx, held).get("pay_to")


def test_a_person_sees_no_other_customers_records(cast: Cast) -> None:
    mine, theirs = Held(), Held()
    invoiced(cast, mine, f"walk:{mine.run}", "postpaid")
    invoiced(cast, theirs, f"walk:{theirs.run}", "postpaid", beside=mine)
    with cast.outside("customer", _party(cast, mine)) as ctx:
        page = start_page(ctx)
        assert len(page["waiting"]) == 1
        assert seen(ctx, "billing_account", theirs.ids["account_of_customer"]) is None


def test_two_accounts_show_both_debts_and_what_they_come_to(cast: Cast) -> None:
    first, second = Held(), Held()
    invoiced(cast, first, f"walk:{first.run}", "postpaid")
    invoiced(cast, second, f"walk:{second.run}", "postpaid", beside=first)
    with cast.staff("setup", SETUP) as ctx:
        party = person_of_two(
            ctx, (UUID(first.ids["customer"]), UUID(second.ids["customer"]))
        )
    with cast.outside("customer", party) as ctx:
        page = start_page(ctx)
        assert len(page["waiting"]) == 2
        total = Decimal(TOTAL) * 2
        assert [line.split()[0].replace(",", "") for line in page["totals"]] == [
            f"{total:.2f}"
        ]


def test_money_paid_in_advance_is_one_figure_and_no_debt(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key)  # prepaid: paid, then charged
    held.ids["pay_amount"] = "50.00"
    with cast.staff("desk", of(RECEIVE)) as ctx:
        _pay(ctx, held, f"{key}:more")
    with cast.outside("customer", _party(cast, held)) as ctx:
        facts = _account_facts(ctx, held)
        assert facts["on_account"] == "50.00"
        assert facts["owed"] == ""  # a prepaid account reads no "still owed"
        assert not start_page(ctx)["waiting"]


def test_the_reference_for_a_transfer_is_the_customer_number(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank = {"bank_name": "Made-up Bank", "account_reference": "0000000000"}
    # the company has offered an account: the walk is about the words to use it
    monkeypatch.setattr(
        own_payments,
        "offered_accounts",
        stand_in(own_payments.offered_accounts, lambda *a: [bank]),
    )
    held = Held()
    invoiced(cast, held, f"walk:{held.run}", "postpaid")
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("money_flows"),
            "customers_pay_in_portal",
            "true",
            tenant_id=ctx.tenant_id,
        )
        number = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).account_number
    with cast.outside("customer", _party(cast, held)) as ctx:
        facts = _account_facts(ctx, held)
        assert facts["number"] == number
        assert "Made-up Bank" in facts["pay_to"]
        assert facts["pay_to"].endswith(f"Use the reference {number}.")
        assert "customer:" not in facts["pay_to"]
