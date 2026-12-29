"""Staff pay a customer's credit back at a browser: the page before each press
shows the amount with its currency (D-2456). The other walks of a pay-back carry
the press out and never draw that page. Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import pay_back
from sqlalchemy import select

from tests.scenarios.books import book_pay_back, open_account
from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.name_check import app_key
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FINANCE, SETUP
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE
from tests.scenarios.staff_browser import signs_in

__all__ = ["app_key"]

HEAD = ("head of finance", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _form_of(desk: Browser, record: str, step: str) -> tuple[Any, str]:
    """The page the record's button leads to, and the address its form posts to."""
    found = rf"/admin/lists/[^/\"]+/actions/{step}/[^\"]+"
    offered = re.search(rf'href="({found})"', desk.open(record).text)
    assert offered, f"{record} does not offer {step}"
    page = desk.open(html.unescape(offered.group(1)))
    target = re.search(rf'action="({found})"', page.text)
    assert target, "the page has no form"
    return page, html.unescape(target.group(1))


@pytest.mark.journey("J40")
def test_a_pay_back_is_shown_asked_and_approved_on_its_pages(
    cast: Cast, database: dict[str, str], own_address: None, app_key: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    account = held.ids["account_of_customer"]
    request = kind("credit_pay_back").model
    with cast.acting(*HEAD) as ctx:
        invoice = ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id == UUID(account),
            )
        ).one()
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            invoice,
            key=f"{key}:credit",
            values={"line": "", "amount": PRICE, "ticket": "", "why": "Not delivered"},
        )
    with cast.staff("setup", SETUP) as ctx:
        for spec, value in (
            (pay_back.ON, "true"),
            (pay_back.NEEDS_NAME_CHECK, "false"),
            (pay_back.CARD_DAYS, "0"),
            (pay_back.ALWAYS_SECOND, "true"),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        open_account(ctx, held, "bank", "asset")
        book_pay_back(ctx, held, key)

    def requests() -> list[Any]:
        with cast.staff("finance", FINANCE) as ctx:
            return list(
                ctx.db.execute(
                    select(request.id, request.amount, request.approved_by).where(
                        request.tenant_id == ctx.tenant_id
                    )
                )
            )

    with browsers(cast) as another, mail_server(cast, database) as mail:
        asks, approves = another(), another()
        for desk, name in ((asks, "asks"), (approves, "approves")):
            signs_in(cast, held, desk, f"{name} {held.run[:8]}", HEAD[1], mail)

        typed = {
            "bank_code": "044",
            "account_number": "0123456789",
            "account_number__again": "0123456789",
            "why": "Leaving",
        }
        page, target = _form_of(
            asks, f"/admin/records/billing_account/{account}", "pay_credit_back"
        )
        # more than there is: refused on the page, nothing kept
        refused = asks.send(page, target, amount="999.00", **typed)
        assert refused.status_code == 409, "more than their credit was taken"
        assert requests() == []
        shown = asks.send(page, target, amount="", **typed)
        assert shown.status_code == 200, "the page before the press is not drawn"
        assert said(shown, f"Paid back NGN: {PRICE}")
        assert requests() == [], "asked for before it was confirmed"
        # the number is typed again: it is never put back into a form
        done = asks.send(shown, target, **typed)
        assert done.status_code == 303, "not asked for"
        ((asked, amount, by),) = requests()
        assert (amount, by) == (Decimal(PRICE), None)
        # the same form sent again: still the one request
        asks.send(shown, target, **typed)
        assert len(requests()) == 1, "asked for twice"

        # whoever asked may not approve it
        page, target = _form_of(
            asks, f"/admin/records/credit_pay_back/{asked}", "approve"
        )
        own = asks.send(asks.send(page, target), target)
        assert own.status_code == 409, "approved their own request"
        assert requests()[0][2] is None

        page, target = _form_of(
            approves, f"/admin/records/credit_pay_back/{asked}", "approve"
        )
        shown = approves.send(page, target)
        assert shown.status_code == 200, "the page before Approve is not drawn"
        assert said(shown, f"Approved NGN: {PRICE}")
        assert approves.send(shown, target).status_code == 303, "not approved"
        ((_, _, by),) = requests()
        assert by, "nobody approved it"
        approves.send(shown, target)  # the same form again
        assert [row[2] for row in requests()] == [by]
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["own:to_be_paid_back"])
        assert owed == -Decimal(PRICE), "not owed to the customer once"
