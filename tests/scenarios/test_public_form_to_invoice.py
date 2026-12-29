"""A new customer, from the public form on the website to the first paid
invoice, every press by somebody hired with a role of the pack.

The form is made and published on its own record, a question at a time.
"Invoice the order" bills what does not bill itself, here the installation. The
plan's first period has no press of any role, only the charge run, with charging
switched on as a test installation may. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.document_queries import get_document_exposure
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_sales.models import Lead, LeadEnquiry, Quote, SalesOrder
from sqlalchemy import select

from tests.scenarios.books import HEAD, open_books_hired
from tests.scenarios.browser import browsers
from tests.scenarios.charging_pressed import charged_by_run, periods, run_charges
from tests.scenarios.invoiced import company_details
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.quoted import sale_starts_the_service
from tests.scenarios.selling import PRICE, _activate, _plan, _tax_code, _terms, an_area

INSTALLATION = "50.00"
_SELLER = ("sales person", "sales")
_CLERK = ("receivables clerk", "receivables_clerk")
_ACCOUNTANT = ("accountant", "accountant")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _the_company(cast: Cast, held: Held, key: str) -> None:
    """What the company sets up once before anybody can write to it."""
    open_books_hired(cast, held, f"{key}:books")
    company_details(cast)
    with cast.acting("administrator", "admin") as ctx:
        an_area(ctx, held, key)
    with cast.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:terms")
        _tax_code(ctx, held, f"{key}:tax")
    with cast.acting("products", "commercial_manager") as ctx:
        _plan(ctx, held, f"{key}:plan")


def _public_form(cast: Cast, held: Held, key: str) -> str:
    """A form with a name, an e-mail address and a message, made and published
    on its record and opened to the public as one that makes leads. The
    opening's id."""
    with cast.acting("administrator", "admin") as ctx:
        make(
            ctx,
            held,
            f"{key}:form",
            "form",
            "intake_form",
            given={"name": f"Contact {held.run[:8]}"},
        )
    for answers, label in (
        ("name", "Name"),
        ("email", "E-mail"),
        ("message", "Message"),
    ):
        values = {"label": label, "kind": "text", "answers": answers}
        if answers != "message":
            values["required"] = "true"
        with cast.acting("administrator", "admin") as ctx:
            act(
                ctx,
                held,
                f"{key}:{answers}",
                "form",
                "intake_form",
                "add_question",
                values=values,
            )
    with cast.acting("administrator", "admin") as ctx:
        act(ctx, held, f"{key}:publish", "form", "intake_form", "publish")
    with cast.acting("administrator", "admin") as ctx:
        return make(
            ctx,
            held,
            f"{key}:opening",
            "opening",
            "form_opening",
            given={
                "form": held.ids["form"],
                "target": "lead",
                "consent_text": "Write to me.",
            },
        )


def _visitor_writes(cast: Cast, held: Held, opening: str, email: str) -> None:
    path = f"/public-form/{opening}"
    with browsers(cast) as another:
        visitor = another()
        page = visitor.open(path)
        assert held.ids["area"] in page.text, "the area can't be chosen"
        found = re.search(r'name="submission_key" value="([^"]+)"', page.text)
        assert found, "the form has no key"
        told = visitor.send(
            page,
            path,
            submission_key=found.group(1),
            name="Walk Newcomer",
            email=email,
            message="I want internet",
            sales_place=held.ids["area"],
            sales_street="2 Made-up Road",
        )
        assert told.status_code == 200, "the form was not taken"


def _take_money(cast: Cast, held: Held, key: str, name: str, amount: Decimal) -> str:
    """The clerk's "New order payment": a deposit with its receipt."""
    with cast.acting(*_CLERK) as ctx:
        return make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "order_payment",
            given={
                "order_id": held.ids["order"],
                "step": "deposit",
                "amount": str(amount),
                "received_reference": f"R-{held.run[:8]}",
                "deposit_id": "",
                "refund_reason": "",
                "why_another": "",
                "why_after_bounce": "",
            },
        )


@pytest.mark.journey("J7", part=True)
def test_from_the_public_form_to_the_first_paid_invoice(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    email = f"new-{held.run[:8]}@example.com"
    _the_company(cast, held, key)

    # 1. the visitor writes on the website; sales finds the lead and takes it
    _visitor_writes(cast, held, _public_form(cast, held, key), email)
    with cast.acting(*_SELLER) as ctx:
        enquiry = ctx.db.scalars(
            select(LeadEnquiry).where(LeadEnquiry.tenant_id == ctx.tenant_id)
        ).one()
        lead = ctx.db.get(Lead, enquiry.lead_id)
        held.ids["lead"], party = str(lead.id), lead.party_id
        sees(ctx, "lead", lead.id)
    for step in ("take", "contacted"):
        with cast.acting(*_SELLER) as ctx:
            carry_out(ctx, Lead, step, UUID(held.ids["lead"]), key=f"{key}:{step}")

    # 2. the quote: the installation and the plan, sent and agreed to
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
                        "description": "Installation",
                        "quantity": "1",
                        "unit_price": INSTALLATION,
                        "line_kind": "other",
                        "for_line": "",
                    }
                ]
            },
        )
    quote = UUID(held.ids["quote"])
    with cast.acting(*_SELLER) as ctx:
        carry_out(
            ctx,
            Quote,
            "add_plan",
            quote,
            key=f"{key}:plan-line",
            values={"plan": held.ids["plan"], "quantity": "1"},
        )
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
    total = Decimal(PRICE) + Decimal(INSTALLATION)
    with cast.acting(*_SELLER) as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        held.ids["order"] = str(order.id)
        assert order.status == "waiting_payment", order.status
        assert order.total == total, "the order is not what was quoted"
        account = ctx.db.scalars(
            select(BillingAccount.id).where(
                BillingAccount.tenant_id == ctx.tenant_id,
                BillingAccount.customer_id == UUID(str(order.customer_ref)),
            )
        ).one()
        held.ids["customer"] = str(order.customer_ref)
        held.ids["account_of_customer"] = str(account)

    # 3. the money, sent twice: counted once. Typed once more, nothing is left
    with cast.acting(*_ACCOUNTANT) as ctx:
        cash = balance(ctx, held.ids["account:cash"])
    paid = _take_money(cast, held, key, "deposit", total)
    assert _take_money(cast, held, key, "deposit", total) == paid, "sent twice"
    with pytest.raises(ActionRefused, match=r"sales\.pay\.left"):
        _take_money(cast, held, key, "typed again", total)
    with cast.acting(*_ACCOUNTANT) as ctx:
        assert (
            balance(ctx, held.ids["account:cash"]) - cash == total
        ), "not counted once"
    cast.run_job("sales", "confirm_paid_orders")

    # 4. the invoice, by the seller's press, paid by the order's money
    with cast.acting(*_SELLER) as ctx:
        assert ctx.db.get(SalesOrder, UUID(held.ids["order"])).status == "confirmed"
        carry_out(
            ctx, SalesOrder, "charge", UUID(held.ids["order"]), key=f"{key}:charge"
        )
    with cast.acting(*_ACCOUNTANT) as ctx:
        invoice = ctx.db.scalars(
            select(BillingDocument).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id == account,
            )
        ).one()
        assert invoice.grand_total == Decimal(INSTALLATION), "not the installation"
        open_ = get_document_exposure(
            ctx.db, scope=TenantScope(ctx.tenant_id), document_id=invoice.id
        )
        assert open_.collectible_receivable.amount == 0, "the invoice is not paid"
        assert balance(ctx, held.ids["account:cash"]) - cash == total
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal(INSTALLATION)
        invoice_id = invoice.id
    with cast.outside("customer", party) as ctx:
        sees(ctx, "billing_invoice", invoice_id)

    # 5. the plan the order sold: started, then charged by the run, out of the
    #    order's money
    sale_starts_the_service(cast, held)
    with cast.acting("desk", "agent") as ctx:
        _activate(ctx, held, f"{key}:activate")
    charged_by_run(cast, held, key)

    def stands() -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Cash taken in, unused credit, earned, owed."""
        with cast.acting(*_ACCOUNTANT) as ctx:
            return (
                balance(ctx, held.ids["account:cash"]) - cash,
                -balance(ctx, held.ids["account:customer_credit"]),
                -balance(ctx, held.ids["account:revenue"]),
                balance(ctx, held.ids["account:receivable"]),
            )

    charged = (total, 0, total, 0)
    assert stands() == charged
    [period] = periods(cast, held)
    assert period.invoice_id != invoice_id, "no invoice of its own"
    with cast.acting(*_ACCOUNTANT) as ctx:
        second = ctx.db.get(BillingDocument, period.invoice_id)
        assert second.grand_total == Decimal(PRICE), "not the plan's price"
        open_ = get_document_exposure(
            ctx.db, scope=TenantScope(ctx.tenant_id), document_id=second.id
        )
        assert open_.collectible_receivable.amount == 0, "the invoice is not paid"
    run_charges(cast)
    assert stands() == charged, "the same period was charged twice"
    assert periods(cast, held) == [period]
    with cast.acting(*_ACCOUNTANT) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 7, 9, 12})
