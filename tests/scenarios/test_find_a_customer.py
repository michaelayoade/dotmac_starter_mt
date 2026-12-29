"""The desk finds a customer by what the caller can say: the name, the account
number, the login of the line, its IP address, the phone number, the e-mail
address. It narrows the list with a filter and opens the customer's record, with
its timeline of invoices and tickets and the lists that hang on it, as the page
draws them for the signed-in agent. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_customers.presentation import CUSTOMER_KIND, LIST_DEFINITION
from dotmac_customers.records import find_customers
from dotmac_customers.screens import load_customer_preview
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.models import ServiceInstance
from dotmac_ui.previews import PreviewViewer
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.internet_service import internet_service, login_of
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, FINANCE, of
from tests.scenarios.selling import _charge, _pay
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_ip_addresses import ADMIN, OPERATOR, _range


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _on_the_list(
    ctx: ListContext, words: str, filters: dict[str, str] | None = None
) -> set[str]:
    """The ids the customer list shows for these words and filters."""
    query = LIST_DEFINITION.build_query(search=words, filters=filters or {})
    return {str(row["id"]) for row in LIST_SPEC.reader.page(ctx, query)}


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.mark.journey("J15")
def test_the_desk_finds_and_opens_a_customer(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = internet_service(cast, held, key)
    # paid and charged, so there is an invoice and a payment to see
    for name, rights, step in (("pay", FINANCE, _pay), ("charge", of(CHARGE), _charge)):
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:site",
            "site",
            "network_site",
            given={
                "code": f"s-{held.run[:8]}",
                "name": "Made-up mast",
                "site_kind": "pop",
            },
        )
    _range(cast, held, "v4", "198.51.100.0/28", "ipv4")
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            ServiceInstance,
            "give_address",
            service,
            key=f"{key}:address",
            values={"range": held.ids["v4"]},
        )
    customer = UUID(held.ids["customer"])
    with cast.acting(*ADMIN) as ctx:
        account = ctx.db.get(CustomerAccount, customer)
        address = ctx.db.get(ServiceInstance, service).fixed_address
        spoken = {
            "name": account.display_name,
            "account number": account.account_number,
            "login": login_of(ctx, service).username,
            "IP address": address,
        }
        for what, words in spoken.items():
            found = find_customers(ctx, words, 10)
            assert [one.id for one in found] == [str(customer)], (what, found)

        opened = load_customer_preview(
            ctx.db,
            str(customer),
            PreviewViewer(principal_id=ctx.actor_id, holds=ctx.can),
            scope=TenantScope(ctx.tenant_id),
        )
        assert opened is not None, "the record does not open"
        assert opened.ref.label == account.display_name

    # the caller says a phone number or an e-mail address: a customer the desk
    # adds with both, by the list's "New customer"
    phone = f"0800{int(held.run[:6], 16):08d}"[:11]
    email = f"caller-{held.run[:8]}@example.com"
    with cast.acting("front desk", "agent") as ctx:
        caller = str(
            run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                {
                    "kind": "person",
                    "category": next(iter(CustomerCategory)).value,
                    "first_name": "Made-up",
                    "last_name": f"Caller {held.run[:8]}",
                    "phone": phone,
                    "email": email,
                },
                None,
                key=f"{key}:caller",
            ).record_id
        )
    with cast.acting("front desk", "agent") as ctx:

        def found_by_words(words: str) -> bool:
            box = [one.id for one in find_customers(ctx, words, 10)]
            return caller in box and caller in _on_the_list(ctx, words)

        assert found_by_words(phone), "not found by the phone number"
        assert found_by_words(email), "not found by the e-mail address"

        # a filter of the list narrows what the words found
        name = f"Caller {held.run[:8]}"
        assert caller in _on_the_list(ctx, name)
        status = LIST_SPEC.reader.records(ctx, [caller])[caller]["status_code"]
        assert caller in _on_the_list(ctx, name, {"status": status})
        assert caller not in _on_the_list(ctx, name, {"status": "closed"})

    # the record's own page, opened at a browser by the desk: the timeline says
    # what happened, the lists hang on it
    with cast.acting("front desk", "agent") as ctx:
        ticket = make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "Made-up question", "customer": str(customer)},
        )
    with cast.acting(*ADMIN) as ctx:
        numbers = ctx.db.scalars(
            select(BillingDocument.document_number).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id
                == UUID(held.ids["account_of_customer"]),
                BillingDocument.document_number.is_not(None),
            )
        ).all()
        assert numbers, "no invoice to look for"
    with browsers(cast) as another:
        desk = another()
        with mail_server(cast, database) as mail:
            signs_in(cast, held, desk, "desk screen", "agent", mail)
        page = desk.open(f"/admin/records/{CUSTOMER_KIND}/{customer}")
        assert said(page, "Timeline")
        assert said(page, "Made-up question"), "the ticket is not on the timeline"
        for number in numbers:
            assert said(page, number), "an invoice is not on the timeline"
        assert '<p class="dmui-notice" role="alert">' not in page.text, (
            "a part of the page failed"
        )
        assert f"/admin/records/ticket/{ticket}" in page.text
        assert said(page, "All 1"), "the tickets list does not hold the one ticket"
