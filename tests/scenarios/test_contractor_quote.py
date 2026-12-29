"""A new contractor is let in on the pages: Purchasing adds them as the firm's
contact and vendor's person and invites them; they are in only after their own
yes, choose a password and set up the second step. They price a request for a
named project, get the order and ask on it for material, which the store
releases. Their later presses are made as the person signed in (``outside``).
The mail server is the only stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.doctype_resource import change_own, own_version
from dotmac_kernel.lists import PORTAL_OPEN
from dotmac_kernel.record_actions import taking
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.models import CompanyContact
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.models import (
    BidLine,
    BidSubmission,
    MaterialRelease,
    PurchaseOrder,
    SourcingEvent,
    SourcingInvitation,
    VendorPerson,
)
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, sees
from tests.scenarios.portal_link import (
    CHOOSE,
    INSTALLER_LOGIN,
    PASSWORD,
    app_address,
    chooses,
    confirms,
    letter,
    second_step,
)
from tests.scenarios.portal_open import switches
from tests.scenarios.portal_person import press
from tests.scenarios.second_step import own_code

__all__ = ["app_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _lets_in(cast: Cast, person: UUID) -> bool:
    with tenant_session(cast.engine, cast.organisation) as db:
        return (
            portal_auth.access_of_party(
                db,
                tenant_id=cast.organisation,
                audience="installer",
                party_id=person,
            )
            is not None
        )


@pytest.mark.journey("J47")
def test_a_contractor_quotes_and_asks_for_material(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    buyer = ("buyer", "purchasing")
    head = ("finance head", "head_of_finance")
    cast.hired(*buyer)
    cast.hired(*head)
    for asked in ("award", "purchase_order"):
        approved_by(cast, ASKED[asked].process, head[1])
    address = f"contractor-{held.run[:8]}@example.test"

    # 0. the firm is made where suppliers are made, its person as its contact
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:supplier",
            "supplier",
            "supplier",
            given={"name": f"Made-up Fibre {held.run[:8]}", "payment_days": "30"},
        )
        firm = str(
            ctx.db.get(kind("supplier").model, UUID(held.ids["supplier"])).supplier
        )
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": firm,
                "first_name": "Ngozi",
                "last_name": held.run,
                "email": address,
            },
        )
        rep = ctx.db.get(CompanyContact, UUID(held.ids["contact"])).person_party_id
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:person",
            "person",
            "vendor_person",
            given={
                "person_id": str(rep),
                "supplier_id": firm,
                "portal": "true",
                "may_quote": "true",
            },
        )

    # invited: asked first, in only after their own yes
    cast.suppliers_see()
    code = own_code(cast, buyer)
    switches(cast, PORTAL_OPEN["installer"], True)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        with cast.acting(*buyer) as ctx, taking() as shown:
            carry_out(
                ctx,
                VendorPerson,
                "invite_to_portal",
                UUID(held.ids["person"]),
                key=f"{key}:invite",
                values={"email": address},
                own_code=code,
            )
        (reference,) = shown
        assert not _lets_in(cast, rep), "let in before their yes"
        confirms(another(), mail, address, reference.value)
        link = letter(mail, address, CHOOSE)
        assert chooses(another(), link, PASSWORD, login=INSTALLER_LOGIN) == 303
        second_step(another(), mail, address)
        assert _lets_in(cast, rep), "not let in after their yes"

    # 1. a quote asked for a named project
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={"code": f"Q{held.run[:6]}", "name": "Made-up build"},
        )
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "quote_request",
            given={
                "title": "Lay the made-up line",
                "project_id": held.ids["project"],
                "opens_at": ctx.now.isoformat(),
                "closes_at": (ctx.now + timedelta(hours=1)).isoformat(),
                "currency_code": "NGN",
                "source_requisition_id": "",
            },
        )
        make(
            ctx,
            held,
            f"{key}:line",
            "line",
            "quote_request_line",
            given={
                "event_id": held.ids["request"],
                "description": "Lay the made-up line",
                "quantity": "1",
                "unit": "job",
                "item_id": "",
                "asset_category_id": "",
            },
        )
        make(
            ctx,
            held,
            f"{key}:ask",
            "ask",
            "quote_invitation",
            given={"event_id": held.ids["request"], "supplier_party_id": firm},
        )
    with cast.acting(*buyer) as ctx:
        act(ctx, held, f"{key}:publish", "request", "quote_request", "publish")
    request = UUID(held.ids["request"])
    with cast.acting(*buyer) as ctx:
        event = ctx.db.get(SourcingEvent, request)
        assert event.project_name == "Made-up build"

    # 2. their own quote
    with cast.outside("installer", rep) as ctx:
        sees(ctx, "quote_invitation", held.ids["ask"])
        carry_out(
            ctx,
            SourcingInvitation,
            "start_quote",
            UUID(held.ids["ask"]),
            key=f"{key}:start",
        )
    with cast.outside("installer", rep) as ctx:
        quote = ctx.db.scalars(
            select(BidSubmission).where(
                BidSubmission.tenant_id == ctx.tenant_id,
                BidSubmission.supplier_party_id == UUID(firm),
            )
        ).one()
        quote_id = quote.id
        line = ctx.db.scalars(
            select(BidLine).where(
                BidLine.tenant_id == ctx.tenant_id, BidLine.bid_id == quote_id
            )
        ).one()
        change_own(
            ctx,
            kind("vendor_quote_line"),
            line.id,
            {"unit_price": "1000000.00"},
            own_version(line),
        )
    with cast.outside("installer", rep) as ctx:
        quote = ctx.db.get(BidSubmission, quote_id)
        change_own(
            ctx,
            kind("vendor_quote"),
            quote_id,
            {"delivery_period_days": "14"},
            own_version(quote),
        )
    with cast.outside("installer", rep) as ctx:
        sent = press(ctx, kind("vendor_quote").code, quote_id, "submit")
        assert sent.status_code == 303, bytes(sent.body).decode()

    # 3. theirs is chosen, and the order made of it is approved
    with cast.acting(*buyer) as ctx:
        later = replace(ctx, now=ctx.now + timedelta(hours=2))
        carry_out(later, SourcingEvent, "close", request, key=f"{key}:close")
    with cast.acting(*buyer) as ctx:
        carry_out(
            ctx,
            BidSubmission,
            "choose",
            quote_id,
            key=f"{key}:choose",
            reason="The only price",
        )
    with cast.acting(*head) as ctx:
        carry_out(ctx, SourcingEvent, "approve", request, key=f"{key}:award")
    with cast.acting(*buyer) as ctx:
        order = ctx.db.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == ctx.tenant_id,
                PurchaseOrder.supplier_party_id == UUID(firm),
            )
        ).one()
        order_id = order.id
        carry_out(ctx, PurchaseOrder, "submit", order_id, key=f"{key}:order")
    with cast.acting(*head) as ctx:
        carry_out(ctx, PurchaseOrder, "approve", order_id, key=f"{key}:order-yes")

    # 4. they ask on their order for material, and purchasing sees it
    with cast.outside("installer", rep) as ctx:
        sent = press(
            ctx,
            kind("purchase_order").code,
            order_id,
            "ask_release",
            set_what="Two made-up drums of cable",
        )
        assert sent.status_code == 303, bytes(sent.body).decode()
    with cast.acting(*buyer) as ctx:
        wanted = ctx.db.scalars(
            select(MaterialRelease.id).where(
                MaterialRelease.tenant_id == ctx.tenant_id,
                MaterialRelease.order_id == order_id,
            )
        ).one()
        sees(ctx, "material_release", str(wanted))
    with cast.outside("installer", rep) as ctx:
        sees(ctx, "material_release", str(wanted))

    # 5. the store releases what was asked, and the vendor sees it
    with cast.acting("store", "stores") as ctx:
        sees(ctx, "material_release", str(wanted))
        carry_out(
            ctx,
            MaterialRelease,
            "release",
            wanted,
            key=f"{key}:release",
            values={"released": "One made-up drum"},
        )
    with cast.outside("installer", rep) as ctx:
        answered = ctx.db.get(MaterialRelease, wanted, populate_existing=True)
        assert answered.status == "released", answered.status
        assert answered.released == "One made-up drum"
