"""Vendors are asked for a price and one is chosen; a vendor is approved and
contracted.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import change_own, import_rows, own_version, send
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.models import (
    BidLine,
    BidSubmission,
    PurchaseOrder,
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
    SupplierApproval,
    SupplierContract,
)
from dotmac_procurement.papers import ORDER_SENT
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, seen, sees
from tests.scenarios.portal_person import page_of, press
from tests.scenarios.supplying import new_supplier

#: No role of the pack holds these: an administrator gives them by hand.
VENDOR_PEOPLE = frozenset(
    {
        "party.party.read",
        "procurement.vendor_person.read",
        "procurement.vendor_person.change",
    }
)

KEEPER = frozenset(
    {
        "procurement.supplier_approval.read",
        "procurement.supplier_approval.change",
        "procurement.supplier_approval.approve",
        "procurement.supplier_contract.read",
        "procurement.supplier_contract.change",
        "party.party.read",
        "payables.supplier.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _company(cast: Cast, held: Held, name: str) -> str:
    own = Held(run=held.run)
    return new_supplier(cast, own, f"walk:{held.run}:{name}", name)


def _quote_of(ctx: ListContext, supplier: str) -> BidSubmission:
    return ctx.db.scalars(
        select(BidSubmission).where(
            BidSubmission.tenant_id == ctx.tenant_id,
            BidSubmission.supplier_party_id == UUID(supplier),
        )
    ).one()


def _price_of(ctx: ListContext, quote: UUID) -> BidLine:
    return ctx.db.scalars(
        select(BidLine).where(
            BidLine.tenant_id == ctx.tenant_id, BidLine.bid_id == quote
        )
    ).one()


@pytest.mark.journey("E20")
def test_a_price_is_asked_for(cast: Cast) -> None:
    """Two vendors are asked, one quotes in the portal and one on paper, the
    cheaper is chosen and approved, and the order made of it is sent."""
    held = Held()
    key = f"walk:{held.run}"
    buyer = ("buyer", "purchasing")
    head = ("finance head", "head_of_finance")
    cheap = _company(cast, held, "Made-up Cables")
    dear = _company(cast, held, "Invented Supplies")
    rep = cast.person("the vendor's person")
    with cast.staff("rights keeper", VENDOR_PEOPLE) as ctx:
        make(
            ctx,
            held,
            f"{key}:person",
            "vendor person",
            "vendor_person",
            given={
                "person_id": str(rep),
                "supplier_id": cheap,
                "portal": "true",
                "may_quote": "true",
            },
        )
    cast.hired(*head)
    for asked in ("award", "purchase_order"):
        approved_by(cast, ASKED[asked].process, head[1])

    # 1. what is asked, and of whom
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "quote_request",
            given={
                "title": "Made-up cable",
                "project_id": "",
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
                "description": "Drop cable",
                "quantity": "100",
                "unit": "m",
                "item_id": "",
                "asset_category_id": "",
            },
        )
    # no vendor is asked yet
    with (
        pytest.raises(SaidRefusal) as said,
        cast.acting(*buyer) as ctx,
    ):
        act(ctx, held, f"{key}:none", "request", "quote_request", "publish")
    assert said.value.word.default == "say which vendors are asked"
    for name, vendor in (("cheap", cheap), ("dear", dear)):
        with cast.acting(*buyer) as ctx:
            make(
                ctx,
                held,
                f"{key}:ask:{name}",
                f"ask {name}",
                "quote_invitation",
                given={"event_id": held.ids["request"], "supplier_party_id": vendor},
            )
    with cast.acting(*buyer) as ctx:
        act(ctx, held, f"{key}:publish", "request", "quote_request", "publish")
    request = UUID(held.ids["request"])

    # 2. the vendor's own quote, in their portal
    cast.suppliers_see()
    with cast.outside("installer", rep) as ctx:
        sees(ctx, "quote_invitation", held.ids["ask cheap"])
        other = seen(ctx, "quote_invitation", held.ids["ask dear"])
        assert other is None, "sees another vendor's invitation"
        carry_out(
            ctx,
            SourcingInvitation,
            "start_quote",
            UUID(held.ids["ask cheap"]),
            key=f"{key}:start",
        )
    with cast.outside("installer", rep) as ctx:
        line = _price_of(ctx, _quote_of(ctx, cheap).id)
        change_own(
            ctx,
            kind("vendor_quote_line"),
            line.id,
            {"unit_price": "9.00"},
            own_version(line),
        )
    with cast.outside("installer", rep) as ctx:
        quote = _quote_of(ctx, cheap)
        change_own(
            ctx,
            kind("vendor_quote"),
            quote.id,
            {"delivery_period_days": "14"},
            own_version(quote),
        )
    # only the vendor prices theirs
    with (
        pytest.raises(SaidRefusal) as said,
        cast.acting(*buyer) as ctx,
    ):
        item = kind("vendor_quote_line")
        line_id = str(_price_of(ctx, _quote_of(ctx, cheap).id).id)
        shown = item.kind.declared.spec.version.read(ctx, line_id)
        send(
            ctx,
            item,
            "change",
            line_id,
            {"unit_price": "1.00"},
            shown,
            key=f"{key}:vendors-price",
        )
    assert said.value.word.default == "only the vendor prices their quote"
    with cast.outside("installer", rep) as ctx:
        chosen = _quote_of(ctx, cheap).id
        code = kind("vendor_quote").code
        # their own page of the quote offers to send it in, and the press does
        assert f"/act/{code}/{chosen}/submit" in page_of(ctx, code, chosen)
        sent = press(ctx, code, chosen, "submit")
        assert sent.status_code == 303, bytes(sent.body).decode()
    # what is handed in is fixed
    with (
        pytest.raises(ActionRefused) as said,
        cast.acting(*buyer) as ctx,
    ):
        item = kind("vendor_quote_line")
        line_id = str(_price_of(ctx, chosen).id)
        shown = item.kind.declared.spec.version.read(ctx, line_id)
        send(
            ctx,
            item,
            "change",
            line_id,
            {"unit_price": "1.00"},
            shown,
            key=f"{key}:not-theirs",
        )
    assert said.value.word is not None
    assert said.value.word.default == "The lines are locked"

    # 3. the other came on paper and is typed by the buyer
    with cast.acting(*buyer) as ctx:
        make(
            ctx,
            held,
            f"{key}:paper",
            "paper",
            "vendor_quote",
            given={
                "event_id": held.ids["request"],
                "supplier_party_id": dear,
                "delivery_period_days": "21",
            },
        )
        asked_line = ctx.db.scalars(
            select(SourcingEventLine.id).where(
                SourcingEventLine.tenant_id == ctx.tenant_id,
                SourcingEventLine.event_id == request,
            )
        ).one()
        make(
            ctx,
            held,
            f"{key}:paper-price",
            "paper price",
            "vendor_quote_line",
            given={
                "bid_id": held.ids["paper"],
                "sourcing_line_id": str(asked_line),
                "unit_price": "12.00",
            },
        )
    with cast.acting(*buyer) as ctx:
        act(ctx, held, f"{key}:paper-in", "paper", "vendor_quote", "submit")

    # 4. chosen only after closing, and approved by another
    # quotes are still taken
    with (
        pytest.raises(ConflictError, match="Close the request for quotes first"),
        cast.acting(*buyer) as ctx,
    ):
        carry_out(
            ctx,
            BidSubmission,
            "choose",
            chosen,
            key=f"{key}:early",
            reason="The lower price",
        )
    with cast.acting(*buyer) as ctx:
        later = replace(ctx, now=ctx.now + timedelta(hours=2))
        carry_out(later, SourcingEvent, "close", request, key=f"{key}:close")
    with cast.acting(*buyer) as ctx:
        carry_out(
            ctx,
            BidSubmission,
            "choose",
            chosen,
            key=f"{key}:choose",
            reason="The lower price",
        )
    with cast.acting(*head) as ctx:
        carry_out(ctx, SourcingEvent, "approve", request, key=f"{key}:award")

    # 5. the order made of the choice is approved and sent
    with cast.acting(*buyer) as ctx:
        row = ctx.db.get(SourcingEvent, request)
        assert str(row.status) == "awarded", f"the request is left {row.status}"
        order = ctx.db.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == ctx.tenant_id,
                PurchaseOrder.supplier_party_id == UUID(cheap),
            )
        ).one()
        order_id = order.id
        carry_out(ctx, PurchaseOrder, "submit", order_id, key=f"{key}:order")
    with cast.acting(*head) as ctx:
        carry_out(ctx, PurchaseOrder, "approve", order_id, key=f"{key}:order-yes")
    with cast.acting(*buyer) as ctx:
        carry_out(ctx, PurchaseOrder, "send_order", order_id, key=f"{key}:order-out")
    with cast.acting(*buyer) as ctx:
        told = ctx.db.scalars(
            select(NoticeMessage.id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == ORDER_SENT.code,
            )
        ).all()
        assert told, "the order went to nobody"


@pytest.mark.journey("E22")
def test_a_vendor_is_approved_and_contracted(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Cables")
    today = datetime.now(UTC).date()
    next_year = today + timedelta(days=365)
    with cast.staff("keeper", KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:approval",
            "approval",
            "supplier_approval",
            given={
                "supplier": supplier,
                "valid_from": today.isoformat(),
                "valid_to": next_year.isoformat(),
            },
        )
    with cast.staff("keeper", KEEPER) as ctx:
        act(ctx, held, f"{key}:approve", "approval", "supplier_approval", "approve")
    with cast.staff("keeper", KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:contract",
            "contract",
            "supplier_contract",
            given={
                "supplier": supplier,
                "title": "Cable, one year",
                "starts_on": today.isoformat(),
                "ends_on": next_year.isoformat(),
            },
        )
    with cast.staff("keeper", KEEPER) as ctx:
        act(ctx, held, f"{key}:activate", "contract", "supplier_contract", "activate")
    with cast.staff("keeper", KEEPER) as ctx:
        approval = ctx.db.get(SupplierApproval, UUID(held.ids["approval"]))
        contract = ctx.db.get(SupplierContract, UUID(held.ids["contract"]))
        assert str(approval.status) == "approved", approval.status
        assert str(contract.status) == "active", contract.status

    # the approved vendors kept until now come in from a file's rows, and are
    # approved by a person like any other
    item = kind("supplier_approval")
    heading = {name: said for said, name in item.headings.items()}
    row = {
        heading["supplier"]: supplier,
        heading["valid_from"]: (next_year + timedelta(days=1)).isoformat(),
        heading["valid_to"]: (next_year + timedelta(days=365)).isoformat(),
    }
    importer = KEEPER | {item.model.__kind__.import_right}
    with cast.staff("keeper", importer) as ctx:
        made, refused = import_rows(ctx, item, [row], key=f"{key}:taken-in")
        assert len(made) == 1 and not refused, refused
    with cast.staff("keeper", KEEPER) as ctx:
        taken = ctx.db.get(SupplierApproval, UUID(made[0]))
        assert str(taken.status) == "asked", "a file approved a supplier"
