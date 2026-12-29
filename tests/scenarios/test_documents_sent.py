"""A customer is sent their documents: the invoice, a receipt, a statement and
a quote, each made into its paper and mailed. The mail server is made up; the paper is
made by the composed renderer. Written new, not run.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument, ConfirmedSettlement
from dotmac_document_rendering import newest_documents
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import Quote
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, FINANCE, FRONT, SALES, SETUP, of
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _charge,
    _pay,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
    new_customer,
)

_PAPERS = frozenset(
    {
        "billing.invoice.read",
        "billing.invoice.issue",
        "billing.account.read",
        "billing.payment.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J63")
def test_a_customer_is_sent_their_documents(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held(ids={"contract_type": "postpaid"})
    key = f"walk:{held.run}"
    address = f"papers-{held.run[:8]}@example.com"
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP) as ctx:
            step(ctx, held, f"{key}:{name}")
    time.sleep(1.1)  # terms start a second after they are recorded
    company_and_area(cast, held, f"{key}:company")
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Reader {held.run[:8]}",
            email=address,
            area=held.ids["area"],
        )
        held.ids["customer"] = str(opened.account.id)
    for name, step in (
        ("account", _account),
        ("subscribe", _subscribe),
        ("activate", _activate),
    ):
        with cast.staff("front", FRONT) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:pay")
    with cast.staff("billing run", of(CHARGE)) as ctx:
        _charge(ctx, held, f"{key}:charge")
    account = UUID(held.ids["account_of_customer"])

    with cast.staff("sales", SALES) as ctx:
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
                    {
                        "description": "Made-up work",
                        "quantity": "1",
                        "unit_price": PRICE,
                    }
                ]
            },
        )
    quote = UUID(held.ids["quote"])

    with mail_server(cast, database) as mail:
        with cast.staff("finance", _PAPERS) as ctx:
            invoice = ctx.db.scalars(
                select(BillingDocument.id).where(
                    BillingDocument.tenant_id == ctx.tenant_id,
                    BillingDocument.billing_account_id == account,
                    BillingDocument.document_kind == "invoice",
                )
            ).one()
        for step in ("pdf", "send"):
            with cast.staff("finance", _PAPERS) as ctx:
                carry_out(
                    ctx, BillingDocument, step, invoice, key=f"{key}:invoice:{step}"
                )
        payment = UUID(held.ids["settlement"])
        for step in ("pdf", "send"):
            with cast.staff("finance", _PAPERS) as ctx:
                carry_out(
                    ctx,
                    ConfirmedSettlement,
                    step,
                    payment,
                    key=f"{key}:receipt:{step}",
                )
        day = ctx.now.date()
        days = {"first_day": day.replace(day=1).isoformat(), "last_day": str(day)}
        held.ids["account"] = str(account)
        for step in ("statement_pdf", "statement_send"):
            with cast.staff("finance", FINANCE | _PAPERS) as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:{step}",
                    "account",
                    "billing_account",
                    step,
                    values=days,
                )
        with cast.staff("sales", SALES) as ctx:
            carry_out(ctx, Quote, "send", quote, key=f"{key}:quote:send")
        letters = [one for one in mail.deliver() if one.address == address]
    assert len(letters) == 4, "invoice, receipt, statement and quote"
    with cast.staff("sales", SALES) as ctx:
        assert newest_documents(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            record_type="sales.quote",
            record_ids=[quote],
        ), "the quote has no paper"
