"""The six special cases of starter-ad-to-sale.md.

The people hold the roles of the standard pack. Visitors write on the public
form by the campaign's link, and what a campaign came to is read on its page.
Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_campaigns.marketing_models import MarketingCampaign
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import Lead, LeadEnquiry, Quote, SalesOrder
from dotmac_sales.settings import PUBLIC_ASKS_HEARD
from sqlalchemy import select

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import fresh, lead_of, to_money
from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.browser_forms import forms_of
from tests.scenarios.hired_staff import own_address
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.meta_provider import LEADS, graph, meta_connection
from tests.scenarios.people import Cast
from tests.scenarios.providers import switched_off
from tests.scenarios.roles import ENQUIRIES
from tests.scenarios.selling import PRICE
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_enquiry_to_accepted_quote import SOURCES
from tests.scenarios.test_public_form_to_invoice import _public_form
from tests.scenarios.test_quote_to_paid import _money, _order_of
from tests.test_integration_organisation_pg import _activate, _key

__all__ = ["own_address"]

_MARKETER = ("marketer", "commercial_manager")
_SELLER = ("sales person", "sales")
_CLERK = ("receivables clerk", "receivables_clerk")
_HEAD = ("finance head", "head_of_finance")
_ENQUIRIES = "Enquiries (by link code)"
_LEADS = "Leads (by link code)"


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secrets are sealed with, made for this run."""
    key = _key("ak-walk-cases")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


def _campaign(cast: Cast, held: Held, name: str) -> tuple[UUID, str]:
    """Made and started by the marketer: its id and link code."""
    code = f"{name}-{held.run[:8]}"
    with cast.acting(*_MARKETER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "marketing_campaign",
            given={"code": code, "name": f"Walk {name} {held.run[:8]}"},
        )
    with cast.acting(*_MARKETER) as ctx:
        carry_out(
            ctx,
            MarketingCampaign,
            "start",
            UUID(held.ids[name]),
            key=f"walk:{held.run}:{name}:start",
        )
    return UUID(held.ids[name]), code


def _follows_the_link(cast: Cast, held: Held, code: str) -> None:
    """A visitor opens the public form by a campaign's link and sends it."""
    path = f"/public-form/{held.ids['opening']}"
    with browsers(cast) as another:
        visitor = another()
        page = visitor.open(f"{path}?c={code}")
        found = re.search(r'name="submission_key" value="([^"]+)"', page.text)
        assert found, "the form has no key"
        told = visitor.send(
            page,
            path,
            submission_key=found.group(1),
            name="Walk Visitor",
            email=f"visitor-{held.run[:8]}@example.com",
            message="I want internet",
            sales_place=held.ids["area"],
            sales_street="2 Made-up Road",
        )
        assert told.status_code == 200, "the form was not taken"


def _enquiry_of(cast: Cast, held: Held, code: str) -> None:
    """The one enquiry that came with this code, and its lead."""
    with cast.acting(*_SELLER) as ctx:
        row = ctx.db.scalars(
            select(LeadEnquiry).where(
                LeadEnquiry.tenant_id == ctx.tenant_id,
                LeadEnquiry.campaign_code == code,
            )
        ).one()
        held.ids["enquiry"] = str(row.id)
        lead_of(ctx, held)


def _screen(cast: Cast, browser: Browser, held: Held, role: str) -> None:
    """``browser`` is signed in as somebody new with this role of the pack."""
    signs_in(cast, Held(), browser, f"{role} screen {held.run[:12]}", role)


def _says(browser: Browser, campaign: UUID, label: str) -> str:
    """A figure as the campaign's page says it."""
    page = browser.open(f"/admin/records/marketing_campaign/{campaign}")
    fact = re.search(
        rf">{re.escape(label)}</dt>\s*<dd[^>]*>(.*?)</dd>", page.text, re.DOTALL
    )
    assert fact, f"the page does not say {label}"
    return html.unescape(re.sub(r"<[^>]+>", "", fact.group(1))).strip()


def _counted_by(browser: Browser, which: str) -> None:
    """The Campaigns settings page: which contact a lead counts for."""
    path = "/admin/settings/page/campaigns.sending"
    page = browser.open(path)
    named = [
        box.name
        for form in forms_of(page.text)
        for box in form.boxes
        if box.name.startswith("v_") and "last" in box.options
    ]
    assert len(named) == 1, "the page does not ask which contact counts"
    saved = browser.send(page, path, reason="How we count", **{named[0]: which})
    assert saved.status_code == 303, "the choice was not saved"


def _sold(cast: Cast, held: Held) -> tuple[UUID, str]:
    """From the campaign's link to a paid and invoiced order: the campaign and
    the id of the payment."""
    key = f"walk:{held.run}"
    _public_form(cast, held, key)
    campaign, code = _campaign(cast, held, "paid")
    _follows_the_link(cast, held, code)
    _enquiry_of(cast, held, code)
    for step in ("take", "contacted"):
        with cast.acting(*_SELLER) as ctx:
            carry_out(ctx, Lead, step, UUID(held.ids["lead"]), key=f"{key}:{step}")
    with cast.acting(*_SELLER) as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={"lead_id": held.ids["lead"], "customer_id": "", "currency": "NGN"},
            lines={
                "quote_line": [
                    {
                        "description": "Made-up plan",
                        "quantity": "1",
                        "unit_price": PRICE,
                    }
                ]
            },
        )
    quote = UUID(held.ids["quote"])
    with cast.acting(*_SELLER) as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.acting(*_SELLER) as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "phone", "somebody_else": "true"},
        )
    with cast.acting(*_SELLER) as ctx:
        held.ids["order"] = str(_order_of(ctx, held).id)
    with cast.acting(*_CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:deposit",
            "deposit",
            "order_payment",
            given=_money(
                held,
                "deposit",
                received_reference=f"R-{held.run[:8]}",
            ),
        )
    cast.run_job("sales", "confirm_paid_orders")
    with cast.acting(*_SELLER) as ctx:
        assert _order_of(ctx, held).status == "confirmed", "not paid"
        carry_out(
            ctx, SalesOrder, "charge", UUID(held.ids["order"]), key=f"{key}:charge"
        )
    with cast.acting(*_HEAD) as ctx:
        customer = UUID(str(_order_of(ctx, held).customer_ref))
        payment = ctx.db.scalars(
            select(ConfirmedSettlement.id)
            .join(
                BillingAccount,
                BillingAccount.id == ConfirmedSettlement.billing_account_id,
            )
            .where(
                ConfirmedSettlement.tenant_id == ctx.tenant_id,
                BillingAccount.customer_id == customer,
            )
        ).one()
    return campaign, str(payment)


@pytest.mark.journey("P1")
def test_one_person_through_two_campaigns(
    company: tuple[Cast, Held], own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    first, _ = _campaign(cast, held, "first")
    second, _ = _campaign(cast, held, "second")
    leads = []
    for which, campaign in (("one", first), ("two", second)):
        with cast.acting(*_SELLER) as ctx:
            make(
                ctx,
                held,
                f"walk:{held.run}:{which}",
                "enquiry",
                "lead_enquiry",
                given={
                    "heard_campaign_id": str(campaign),
                    "name": "Walk Twice",
                    "phone": "",
                    "email": f"twice-{held.run[:8]}@example.com",
                    "source_kind": "phone",
                    "source_ref": "",
                    "conversation_ref": "",
                },
            )
            leads.append(lead_of(ctx, held)[0])
    assert leads[0] == leads[1], "a second open lead was made for one person"

    with browsers(cast) as another:
        marketing = another()
        _screen(cast, marketing, held, "commercial_manager")

        def counted() -> list[tuple[str, str]]:
            return [
                (_says(marketing, one, _ENQUIRIES), _says(marketing, one, _LEADS))
                for one in (first, second)
            ]

        assert counted() == [("1", "1"), ("1", "0")], "not counted by first contact"
        _counted_by(marketing, "last")
        assert counted() == [("1", "0"), ("1", "1")], "the setting changes nothing"
        _counted_by(marketing, "first")


@pytest.mark.journey("P1")
def test_a_wrong_or_unknown_code(company: tuple[Cast, Held], own_address: None) -> None:
    cast, setup = company
    held = fresh(setup)
    _public_form(cast, held, f"walk:{held.run}")
    campaign, _ = _campaign(cast, held, "known")
    code = f"nobody-{held.run[:8]}"
    _follows_the_link(cast, held, code)
    _enquiry_of(cast, held, code)
    with cast.acting(*_SELLER) as ctx:
        kept = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
        assert kept.campaign_id is None, "an unknown code joined a campaign"
    with browsers(cast) as another:
        sales, marketing = another(), another()
        _screen(cast, sales, held, "sales")
        _screen(cast, marketing, held, "commercial_manager")
        page = sales.open(f"/admin/records/lead_enquiry/{held.ids['enquiry']}")
        assert said(page, "Unknown code"), "not said to be unknown"
        assert said(page, code), "the code is not kept as it came"
        assert _says(marketing, campaign, _ENQUIRIES) == "0", "spread over campaigns"


@pytest.mark.journey("P1")
def test_a_payment_taken_back(company: tuple[Cast, Held], own_address: None) -> None:
    cast, setup = company
    held = fresh(setup)
    campaign, payment = _sold(cast, held)
    with browsers(cast) as another:
        finance = another()
        _screen(cast, finance, held, "head_of_finance")
        assert _says(finance, campaign, "Received") == f"NGN {PRICE}"
        with cast.acting(*_HEAD) as ctx:
            carry_out(
                ctx,
                ConfirmedSettlement,
                "bounced",
                UUID(payment),
                key=f"walk:{held.run}:bounced",
                values={"back": "", "why": "The bank returned it"},
            )
        assert _says(finance, campaign, "Received") == "None yet", "still received"


@pytest.mark.journey("P1")
def test_without_money_rights_counts_not_amounts(
    company: tuple[Cast, Held], own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    campaign, _ = _sold(cast, held)
    with browsers(cast) as another:
        reader = another()
        _screen(cast, reader, held, "supervisor")
        for label in (_ENQUIRIES, _LEADS, "Quotes", "Orders", "Customers"):
            assert _says(reader, campaign, label) == "1", label
        for label in ("Value won", "Invoiced", "Received"):
            assert _says(reader, campaign, label) == "Not shown", label


@pytest.mark.journey("P1")
def test_a_lead_form_delivered_twice(
    company: tuple[Cast, Held], app_key: None, own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    account = str(int(held.run[:8], 16))
    lead_id = f"8{account}"
    # what Meta answers for the page's form; the answers are made up
    answered = {
        "id": lead_id,
        "created_time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+0000"),
        "ad_id": f"3{account}",
        "field_data": [
            {"name": "full_name", "values": ["Walk Twice"]},
            {"name": "email", "values": [f"form-twice-{held.run[:8]}@example.com"]},
        ],
    }
    # read, read again, and once more after the connection was paused
    with meta_connection(
        cast,
        held,
        flow=LEADS,
        account=account,
        answers=graph(leads=(answered,)),
        again=True,
    ) as read:
        read()
        read()
    with cast.staff("sales", ENQUIRIES) as ctx:
        kept = ctx.db.scalars(
            select(LeadEnquiry).where(LeadEnquiry.source_ref == lead_id)
        ).all()
        assert len(kept) == 1, "taken in twice"
        party = ctx.db.get(Lead, kept[0].lead_id).party_id
        made = ctx.db.scalars(select(Lead.id).where(Lead.party_id == party)).all()
        assert made == [kept[0].lead_id], "two leads for one form"


@pytest.mark.journey("P1")
def test_the_lead_works_without_the_campaign_module(
    company: tuple[Cast, Held], own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    _public_form(cast, held, f"walk:{held.run}")
    campaign, code = _campaign(cast, held, "off")
    running = f"Walk off {held.run[:8]}"
    wording = f"Radio {held.run[:8]}"
    with cast.staff("sales setup", SOURCES) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:source",
            "source",
            "lead_source",
            given={"name": wording, "ends_on": "", "public_label": wording},
        )
    cast.switch_on(PUBLIC_ASKS_HEARD)
    path = f"/public-form/{held.ids['opening']}"
    with browsers(cast) as another:
        visitor, sales, marketing = another(), another(), another()
        _screen(cast, sales, held, "sales")
        _screen(cast, marketing, held, "commercial_manager")
        assert running in visitor.open(path).text, "the campaign is not offered"
        with switched_off("campaigns"):
            form = visitor.open(path).text
            assert wording in form, "the lead source is not offered"
            assert running not in form, "a campaign of a switched-off module"
            _follows_the_link(cast, held, code)
            _enquiry_of(cast, held, code)
            with cast.acting(*_SELLER) as ctx:
                kept = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
                assert kept.campaign_code == code, "the code is not kept"
                assert kept.campaign_id is None, "joined a switched-off campaign"
            page = sales.open(f"/admin/records/lead_enquiry/{held.ids['enquiry']}")
            assert said(page, code), "the code is not shown"
            assert not said(page, "Unknown code"), "said without campaigns"
            to_money(cast, held)
        assert _says(marketing, campaign, _ENQUIRIES) == "1", "not counted again"
