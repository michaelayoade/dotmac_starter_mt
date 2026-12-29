"""A contract is made for a customer and signed by them in the portal: the
desk adds the customer and invites them, the customer chooses a password and
signs in, reads the version the commercial manager made and signs it, takes
their signed copy, and staff see who signed. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_commercial_agreements import contract_link
from dotmac_commercial_agreements.contract_models import ContractVersion
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import LISTS_DOMAIN
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import Quote, SalesOrder
from dotmac_template_studio.contexts import registered_contexts
from dotmac_template_studio.template_list import LIST as TEMPLATES
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, sees
from tests.scenarios.portal_signin import invited_and_signed_in
from tests.scenarios.staff_browser import signs_in

ADMIN = ("administrator", "admin")
SELLER = ("sales person", "sales")
DESK = ("desk", "agent")
COMMERCIAL = ("commercial manager", "commercial_manager")
_WORDING = "Made-up wording: the service is supplied as described."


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


@pytest.mark.journey("J63")
def test_a_contract_is_signed_in_the_portal(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"signer-{held.run[:8]}@example.com"
    signer = f"Signer {held.run[:8]}"
    with cast.acting(*DESK) as ctx:
        account = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Made-up",
                "last_name": signer,
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": address,
            },
            None,
            key=f"{key}:customer",
        ).record_id
    account_id = UUID(str(account))
    # the signing pages follow the contract link's switch, off at first
    with cast.acting(*ADMIN) as ctx:
        upsert_by_key(
            ctx.db,
            LISTS_DOMAIN,
            f"outside_link.{contract_link.PURPOSE}",
            True,
            tenant_id=ctx.tenant_id,
        )

    with mail_server(cast, database) as mail, browsers(cast) as another:
        customer = another()
        invited_and_signed_in(cast, held, customer, mail, DESK, account_id, address)
        assert (
            "/portal/agreements/sign" not in customer.open("/portal/agreements").text
        ), "something to sign before a contract was made"

        with cast.acting(*COMMERCIAL) as ctx:
            make(
                ctx,
                held,
                f"{key}:contract",
                "contract",
                "customer_contract",
                given={
                    "customer_id": str(account_id),
                    "title": "Made-up supply",
                    "starts_on": datetime.now(UTC).date().isoformat(),
                    "renews_months": "0",
                    "notice_days": "30",
                },
            )
        with cast.acting(*COMMERCIAL) as ctx:
            act(
                ctx,
                held,
                f"{key}:version",
                "contract",
                "customer_contract",
                "new_version",
                values={
                    "wording": _WORDING,
                    "new_renews": "0",
                    "new_notice": "30",
                },
            )
        with cast.acting(*COMMERCIAL) as ctx:
            version = ctx.db.scalars(
                select(ContractVersion.id).where(
                    ContractVersion.tenant_id == ctx.tenant_id,
                    ContractVersion.contract_id == UUID(held.ids["contract"]),
                )
            ).one()

        listed = customer.open("/portal/agreements")
        assert said(listed, "Made-up supply"), "the contract is not listed to sign"
        page = customer.open(f"/portal/agreements/sign?order={version}")
        assert said(page, _WORDING), "the text to sign is not shown"
        shown = re.search(r'name="fingerprint" value="([^"]+)"', page.text)
        assert shown, "the page carries no fingerprint of the text"
        done = customer.send(
            page,
            "/portal/agreements/sign",
            order=str(version),
            fingerprint=shown.group(1),
            name=signer,
            email=address,
            agree="yes",
        )
        assert done.status_code == 303, "not signed"
        after = customer.open("/portal/agreements")
        assert f"sign?order={version}" not in after.text, "still asked to sign"
        copy = re.search(r'href="(/portal/agreements/copy/[^"]+)"', after.text)
        assert copy, "no signed copy is offered"
        paper = customer.client.get(copy.group(1))
        assert paper.status_code == 200 and paper.content.startswith(b"%PDF"), (
            "the copy is not a paper"
        )

    with cast.acting(*COMMERCIAL) as ctx:
        sees(ctx, "contract_version", str(version))
        row = ctx.db.get(ContractVersion, version, populate_existing=True)
        assert row.signed_name == signer and row.signed_at, "who signed is not kept"


_TERMS = "Made-up terms: what was ordered is supplied as described."


@pytest.mark.journey("J63")
def test_a_confirmed_order_is_signed_in_the_portal(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    """The terms are a template on the channel document, written and published
    on the template pages; until then nothing of the order can be signed."""
    held = Held()
    key = f"walk:{held.run}"
    address = f"buyer-{held.run[:8]}@example.com"
    buyer = f"Buyer {held.run[:8]}"
    with cast.acting(*DESK) as ctx:
        held.ids["customer"] = str(
            run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                {
                    "kind": "person",
                    "category": next(iter(CustomerCategory)).value,
                    "first_name": "Made-up",
                    "last_name": buyer,
                    "phone": f"0700{int(held.run[:6], 16):08d}"[:11],
                    "email": address,
                },
                None,
                key=f"{key}:customer",
            ).record_id
        )
    account_id = UUID(held.ids["customer"])
    with cast.acting(*ADMIN) as ctx:
        upsert_by_key(
            ctx.db,
            LISTS_DOMAIN,
            f"outside_link.{contract_link.PURPOSE}",
            True,
            tenant_id=ctx.tenant_id,
        )

    with cast.acting(*SELLER) as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={
                "lead_id": "",
                "customer_id": held.ids["customer"],
                "currency": "NGN",
            },
            lines={
                "quote_line": [
                    {"description": "A visit", "quantity": "1", "unit_price": "5000"}
                ]
            },
        )
    quote = UUID(held.ids["quote"])
    with cast.acting(*SELLER) as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.acting(*SELLER) as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "in_person", "somebody_else": "false"},
        )
    with cast.acting(*COMMERCIAL) as ctx:
        sold = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        order = sold.id
        if sold.status == "waiting_payment":
            carry_out(
                ctx,
                SalesOrder,
                "confirm",
                order,
                key=f"{key}:confirm",
                reason="pays after",
                values={"despite_coverage": ""},
            )

    with mail_server(cast, database) as mail, browsers(cast) as another:
        customer = another()
        invited_and_signed_in(cast, held, customer, mail, DESK, account_id, address)
        sign = f"/portal/agreements/sign?order={order}"
        assert f"sign?order={order}" not in customer.open("/portal/agreements").text, (
            "something to sign before the terms were published"
        )

        with cast.acting(*ADMIN) as ctx:
            template = run_action(
                ctx,
                TEMPLATES,
                "new",
                "",
                {
                    "context": registered_contexts()[0].name,
                    "code": "agreement_terms",
                    "template_name": "Order terms",
                    "channel": "document",
                },
                None,
                key=f"{key}:terms",
            ).record_id
        office = another()
        signs_in(cast, held, office, "office admin", "admin")
        versions = f"/admin/templates/{template}"
        saved = office.send(
            office.open(versions),
            f"{versions}/versions",
            subject="",
            body=_TERMS,
            html_body="",
            layout_slug="",
        )
        assert said(saved, "Saved version 1"), "the terms were not saved"
        compared = office.open(f"{versions}/versions/1/confirm")
        seen_version = re.search(r'name="seen" value="([^"]+)"', compared.text)
        assert seen_version, "nothing to compare before publishing"
        published = office.send(
            compared,
            f"{versions}/versions/1/publish",
            seen=seen_version.group(1),
            confirm="yes",
        )
        assert said(published, "Version 1 is now published."), "not published"

        assert f"sign?order={order}" in customer.open("/portal/agreements").text, (
            "the confirmed order is not listed to sign"
        )
        page = customer.open(sign)
        assert said(page, _TERMS), "the terms are not shown"
        shown = re.search(r'name="fingerprint" value="([^"]+)"', page.text)
        assert shown, "the page carries no fingerprint of the text"
        done = customer.send(
            page,
            "/portal/agreements/sign",
            order=str(order),
            fingerprint=shown.group(1),
            name=buyer,
            email=address,
            agree="yes",
        )
        assert done.status_code == 303, "not signed"
        after = customer.open("/portal/agreements")
        assert f"sign?order={order}" not in after.text, "still asked to sign"
        copy = re.search(r'href="(/portal/agreements/copy/[^"]+)"', after.text)
        assert copy, "no signed copy is offered"
        paper = customer.client.get(copy.group(1))
        assert paper.status_code == 200 and paper.content.startswith(b"%PDF"), (
            "the copy is not a paper"
        )
