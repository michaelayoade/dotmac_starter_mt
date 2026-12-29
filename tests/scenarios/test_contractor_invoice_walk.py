"""J47, the money: a contractor asks an advance and hands in their invoice from
their own order, staff send it back, approve it, and they read it paid.

Written new, not run. One application is played, the one with the work: what
finance does with each (make the advance, book, pay) happens in the other
application and arrives here through the flow's own entry. That other side is
E19's, the other end of J47, and is not walked here.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.db import tenant_session
from dotmac_kernel.doctype_resource import send
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company
from dotmac_payables import contractor_invoice
from dotmac_payables.contractor_portal import HANDING_IN
from dotmac_payables.invoice_records import ContractorInvoice
from dotmac_payables.models import ContractorInvoiceShare
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.models import PurchaseOrder
from sqlalchemy import select

from tests.file_use_support import PNG
from tests.scenarios.company import approved_by
from tests.scenarios.finance_elsewhere import send_supplier_money_there
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import attach, page_of, press

#: A small picture: what a phone sends of a paper.
_PAPER = PNG


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _paper(ctx: ListContext, number: str) -> ContractorInvoice:
    return ctx.db.scalars(
        select(ContractorInvoice).where(
            ContractorInvoice.tenant_id == ctx.tenant_id,
            ContractorInvoice.their_number == number,
        )
    ).one()


def _finance_says(cast: Cast, invoice: UUID, approval: int, **said: str) -> None:
    """What the other application answers, by the flow's own entry."""
    with tenant_session(cast.engine, cast.organisation) as db:
        contractor_invoice.take_answer(
            db,
            SimpleNamespace(
                tenant_id=cast.organisation,
                payload={
                    "source_application": "fin",
                    "record": {"invoice": str(invoice), "approval": approval, **said},
                },
            ),
        )


@pytest.mark.journey("J47")
def test_a_contractor_is_paid_from_their_order(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    buyer = ("buyer", "purchasing")
    clerk = ("clerk", "payables_clerk")
    head = ("finance head", "head_of_finance")
    cast.hired(*buyer)
    cast.hired(*clerk)
    cast.hired(*head)
    approved_by(cast, ASKED["purchase_order"].process, head[1])
    rep = cast.person("the contractor's person")
    colleague = cast.person("the contractor's colleague")
    today = datetime.now(UTC).date().isoformat()

    with cast.acting(*buyer) as ctx:  # purchasing names a vendor and its people
        firm = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,  # not asked for a company confirmed as new
                actor=UUID(ctx.actor_id),
                company=NewCompany(f"Made-up Fibre {held.run[:8]}", confirmed_new=True),
            )
        )
        for name, person in (("person", rep), ("colleague", colleague)):
            make(
                ctx,
                held,
                f"{key}:{name}",
                f"vendor {name}",
                "vendor_person",
                given={
                    "person_id": str(person),
                    "supplier_id": firm,
                    "portal": "true",
                    "may_bill": "true",
                },
            )
    with cast.acting(*clerk) as ctx:
        make(
            ctx,
            held,
            f"{key}:terms",
            "terms",
            "supplier",
            given={"existing_supplier": firm},
        )
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:order",
            "order",
            "purchase_order",
            given={
                "supplier_party_id": firm,
                "ordered_on": today,
                "currency_code": "NGN",
                "source_requisition_id": "",
            },
            lines={
                "purchase_order_line": [
                    {
                        "description": "Lay the made-up line",
                        "quantity_ordered": "1",
                        "unit": "job",
                        "unit_price": "1000000.00",
                        "item_id": "",
                    }
                ]
            },
        )
    order = UUID(held.ids["order"])
    with cast.acting(*buyer) as ctx:
        carry_out(ctx, PurchaseOrder, "submit", order, key=f"{key}:submit")
    with cast.acting(*head) as ctx:
        carry_out(ctx, PurchaseOrder, "approve", order, key=f"{key}:yes")

    ordered = kind("purchase_order").code
    theirs = kind("contractor_invoice").code
    cast.suppliers_see()

    # off: no button
    with cast.outside("installer", rep) as ctx:
        assert f"/{order}/ask_advance" not in page_of(ctx, ordered, order)

    cast.switch_on(HANDING_IN)
    send_supplier_money_there(
        cast, database, head, application="fin", key=f"{key}:money-there"
    )

    # 1. the advance
    with cast.outside("installer", rep) as ctx:
        sent = press(
            ctx,
            ordered,
            order,
            "ask_advance",
            set_advance_number="ADV-1",
            set_asked_on=today,
            set_advance_net="300000.00",
            set_advance_for="Cable to be bought",
        )
        assert sent.status_code == 303, bytes(sent.body).decode()
    with cast.outside("installer", rep) as ctx:
        advance = _paper(ctx, "ADV-1").id
        assert press(ctx, theirs, advance, "hand_in").status_code == 303
    with cast.acting(*head) as ctx:
        carry_out(ctx, ContractorInvoice, "approve", advance, key=f"{key}:advance-yes")
    with cast.acting(*head) as ctx:
        assert ctx.db.get(ContractorInvoiceShare, advance).what == "advance"
    _finance_says(cast, advance, 1, state="made", bill="ADV-000001")
    _finance_says(
        cast,
        advance,
        1,
        state="paid",
        paid="285000.00",
        withheld="15000.00",
        open="0",
        paid_on=today,
    )

    # a second advance of 800,000 is above the order
    with cast.outside("installer", rep) as ctx:
        sent = press(
            ctx,
            ordered,
            order,
            "ask_advance",
            set_advance_number="ADV-2",
            set_asked_on=today,
            set_advance_net="800000.00",
            set_advance_for="More cable",
        )
        assert sent.status_code == 303, bytes(sent.body).decode()
    with cast.outside("installer", rep) as ctx:
        second = _paper(ctx, "ADV-2").id
        refused = press(ctx, theirs, second, "hand_in")
        assert "paid ahead" in bytes(refused.body).decode()

    # 2. the invoice, sent back once
    with cast.outside("installer", rep) as ctx:
        sent = press(
            ctx,
            ordered,
            order,
            "hand_in_invoice",
            set_their_number="INV-1",
            set_billed_on=today,
            set_net="1000000.00",
            set_tax="75000.00",
            set_what_for="The made-up line, laid",
        )
        assert sent.status_code == 303, bytes(sent.body).decode()
    with cast.outside("installer", rep) as ctx:
        invoice = _paper(ctx, "INV-1").id
        added = attach(ctx, theirs, invoice, _PAPER)
        assert added.status_code == 303, bytes(added.body).decode()
    # a colleague of the firm opens the file and can't take it off
    with cast.outside("installer", colleague) as ctx:
        road = record_files_road()
        assert road is not None and road.named is not None
        assert road.removable is not None
        assert len(road.named(ctx, theirs, invoice)) == 1
        assert not road.removable(ctx, theirs, invoice)
    with cast.outside("installer", rep) as ctx:
        assert press(ctx, theirs, invoice, "hand_in").status_code == 303
    with cast.acting(*clerk) as ctx:
        carry_out(
            ctx,
            ContractorInvoice,
            "send_back",
            invoice,
            key=f"{key}:back",
            values={"sent_back_why": "Name the street in what it is for."},
        )
    with cast.outside("installer", rep) as ctx:
        assert "Name the street" in page_of(ctx, theirs, invoice)
        assert press(ctx, theirs, invoice, "hand_in").status_code == 303

    # 3. nothing is accepted yet: the clerk says why, the head approves
    with cast.acting(*clerk) as ctx:
        item = kind("contractor_invoice")
        shown = item.kind.declared.spec.version.read(ctx, str(invoice))
        send(
            ctx,
            item,
            "change",
            str(invoice),
            {"over_reason": "Work seen on site, receipt to follow."},
            shown,
            key=f"{key}:why",
        )
    with cast.acting(*head) as ctx:
        carry_out(ctx, ContractorInvoice, "approve", invoice, key=f"{key}:invoice-yes")

    # 4. finance books and pays, and the contractor reads it
    _finance_says(
        cast,
        invoice,
        1,
        state="paid",
        bill="BILL-000001",
        billed="1000000.00",
        tax="75000.00",
        paid="1025000.00",
        withheld="50000.00",
        open="0",
        paid_on=today,
    )
    with cast.outside("installer", rep) as ctx:
        page = page_of(ctx, theirs, invoice)
        assert "BILL-000001" in page
        assert "Work seen on site" not in page, "reads our own note"
        act_refused = press(ctx, theirs, invoice, "hand_in")
        assert act_refused.status_code != 303
