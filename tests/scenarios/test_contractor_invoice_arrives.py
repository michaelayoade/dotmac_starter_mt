"""E19: a contractor's invoice made in the application with the work arrives
here, is billed, booked and paid, and that application reads it paid. The other
end of J47, whose own side is test_contractor_invoice_walk.

Stand-ins: the other application's two lists and the paper of an invoice,
served on this computer to the real feed connector; what it reads back it asks
over HTTP with a key made on the keys page. The secrets keys are hashed and
sealed with are made up.

One contractor, four invoices of theirs: one with its paper, one for a visit,
an advance and one that is refused. Written new, not run.

| Step | Code |
|---|---|
| their contractor arrives, taken as a supplier | supplier_offer "take_new" |
| visit billing on; their visits to pay arrive | visits.VISIT_BILLING, received.take |
| their invoices arrive and wait | invoice_offers.take, the flow's apply |
| the paper is fetched after | integration:feed_file |
| "Make a draft bill" | invoice_offer "draft_bill" |
| "Bill these visits", their invoice put on it | bill_these, use_for_visits |
| "Make an advance", paid | invoice_offer "make_advance", "pay" |
| "Refuse it", with why | invoice_offer "refuse" |
| the advance comes off the visit's bill | supplier_bill "advances" |
| bills booked, the other paid | supplier_bill "book"; payment "approve", "pay" |
| they read the answers | the published list contractor_invoice_answers |
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_files import LocalDiskStorageProvider, cleanup
from dotmac_files.links import list_file_links
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.testing.commands import planted, refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables import invoice_offers, visits
from dotmac_payables.invoice_records import InvoiceOffer, OfferState
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierBill,
    SupplierOffer,
    SupplierTerms,
    SupplierVisit,
)
from sqlalchemy import select

from tests.file_use_support import PNG
from tests.scenarios.books import ACCOUNTANT, HEAD, open_account, open_books_hired
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.other_app import (
    connection_key,
    hashing_keys,
    keeping,
    reading,
    sealing,
)
from tests.scenarios.people import Cast
from tests.scenarios.portal_open import switches
from tests.scenarios.queued import run_queued
from tests.scenarios.supplying import approve_payment, by_hand, withholds_nothing

_CLERK = ("payables", "payables_clerk")
_SECOND_HEAD = ("second head of finance", "head_of_finance")
#: The name the other application gives itself on every answer of its lists.
_THEIRS = "made_up_sub"
_NET = Decimal("250.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with hashing_keys(), sealing(made):
        yield made
    made.close()


@pytest.mark.journey("E19")
def test_their_contractors_invoice_is_billed_and_paid(
    cast: Cast, tmp_path: Path
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    run = held.run[:8]
    firm, invoice = f"contractor-{run}", f"invoice-{run}"
    today = datetime.now(UTC).date()

    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*HEAD) as ctx:
        withholds_nothing(ctx)
    with cast.acting(*ACCOUNTANT) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        bank = open_account(ctx, held, "bank", "asset")
        ahead = open_account(ctx, held, "advances", "asset")
    switches(cast, visits.VISIT_BILLING, True)

    for_visits, advance, refused = (
        f"{invoice}-visits",
        f"{invoice}-advance",
        f"{invoice}-refused",
    )
    visit, visit_number = f"visit-{run}", f"V-{run}"
    folder = LocalDiskStorageProvider(tmp_path)

    with (
        planted(cleanup, "_PROVIDERS", {folder.code: folder}),
        keeping(cast, held, "suppliers", "suppliers") as (vendors, read_vendors),
        keeping(cast, held, "contractor_work", "contractor_work", name="work") as (
            work,
            read_work,
        ),
        keeping(
            cast,
            held,
            "contractor_invoices",
            "contractor_invoices",
            name="invoices",
            files=True,
        ) as (invoices, read_invoices),
    ):
        # 1. their contractor becomes a supplier here
        vendors.publish((firm, 1, {"name": f"Made-up Fibre {run}"}))
        read_vendors()
        with cast.acting(*_CLERK) as ctx:
            held.ids["vendor"] = str(_vendor(ctx, firm).id)
            act(
                ctx,
                held,
                f"{key}:accept",
                "vendor",
                "supplier_offer",
                "take_new",
                values={"payment_days": "30"},
            )
            company = _vendor(ctx, firm).supplier
            terms = str(
                ctx.db.scalars(
                    select(SupplierTerms.id).where(
                        SupplierTerms.tenant_id == ctx.tenant_id,
                        SupplierTerms.supplier == company,
                    )
                ).one()
            )
        with cast.acting(*_CLERK) as ctx:
            item = kind("supplier")
            save(
                ctx,
                item,
                terms,
                {
                    "currency_code": "NGN",
                    "expense_account": cost,
                    "liability_account": owed,
                },
                {},
                item.kind.declared.spec.version.read(ctx, terms),
                key=f"{key}:terms",
            )

        # 2. a visit of theirs that is to be paid from here
        work.publish(
            (
                visit,
                1,
                {
                    "number": visit_number,
                    "day": today.isoformat(),
                    "contractor": firm,
                    "project": None,
                    "currency": "NGN",
                    "net": str(_NET),
                    "approved_at": datetime.now(UTC).isoformat(),
                    "state": "approved",
                    "request": 0,
                    "tick_only": False,
                    "booked_on": None,
                },
            )
        )
        read_work()
        cast.run_job("payables", "visit_register")

        # 3. their approved invoices arrive, and nothing is made of them
        def sent(number: str, what_for: str, **more: object) -> dict[str, object]:
            return {
                "number": number,
                "contractor": firm,
                "billed_on": today.isoformat(),
                "due_on": (today + timedelta(days=30)).isoformat(),
                "currency": "NGN",
                "net": str(_NET),
                "tax": "0",
                "what_for": what_for,
                "project": None,
                "works": [],
                "approval": 1,
                "over_reason": None,
                "answered": None,
                "what": "invoice",
                **more,
            }

        paper = invoices.attach(invoice, "paper", PNG)
        invoices.publish(
            (
                invoice,
                1,
                sent(f"INV-{run}", "The made-up line, laid", files=[paper]),
            ),
            (for_visits, 1, sent(f"VIS-{run}", "The made-up visit", works=[visit])),
            (advance, 1, sent(f"ADV-{run}", "Cable to be bought", what="advance")),
            (refused, 1, sent(f"REF-{run}", "Work nobody ordered")),
        )
        read_invoices()
        with cast.acting(*_CLERK) as ctx:
            offer = _offer(ctx, invoice)
            assert offer.standing == OfferState.WAITING, offer.standing
            assert offer.waits is None, offer.waits
            assert offer.supplier == company, "not matched to their contractor"
            held.ids["offer"] = str(offer.id)
            held.ids["for_visits"] = str(_offer(ctx, for_visits).id)
            held.ids["ahead"] = str(_offer(ctx, advance).id)
            held.ids["refused"] = str(_offer(ctx, refused).id)

        # 4. the paper has not arrived: nothing is made of the invoice yet
        with (
            refused_saying("Its files have not arrived yet."),
            cast.acting(*_CLERK) as ctx,
        ):
            act(ctx, held, f"{key}:early", "offer", "invoice_offer", "draft_bill")
        assert run_queued(cast, "integration:feed_file", "intg.file:%") == 1
        with cast.acting(*_CLERK) as ctx:
            assert _offer(ctx, invoice).file_note is None
            act(ctx, held, f"{key}:draft", "offer", "invoice_offer", "draft_bill")
            offer = _offer(ctx, invoice)
            assert offer.standing == OfferState.ON_BILL, offer.standing
            held.ids["bill"] = str(offer.bill_id)
        with cast.acting(*_CLERK) as ctx:  # their paper is on our bill
            (on_bill,) = list_file_links(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                record_type=invoice_offers.BILL_TYPE,
                record_id=UUID(held.ids["bill"]),
            )
            assert str(on_bill.file_id) == _offer(ctx, invoice).files_taken["paper"]

        # 5. the invoice for the visit: the visit is billed, theirs put on it
        with cast.acting(*ACCOUNTANT) as ctx:
            row = ctx.db.scalars(
                select(SupplierVisit).where(
                    SupplierVisit.tenant_id == ctx.tenant_id,
                    SupplierVisit.visit_number == visit_number,
                )
            ).one()
            carry_out(ctx, SupplierVisit, "bill_these", row.id, key=f"{key}:visits")
        with cast.acting(*ACCOUNTANT) as ctx:
            act(
                ctx,
                held,
                f"{key}:use",
                "for_visits",
                "invoice_offer",
                "use_for_visits",
            )
            used = _offer(ctx, for_visits)
            assert used.standing == OfferState.ON_BILL, used.standing
            held.ids["visit_bill"] = str(used.bill_id)

        # 6. the advance, made and paid; the other one refused
        with cast.acting(*ACCOUNTANT) as ctx:
            act(
                ctx,
                held,
                f"{key}:advance",
                "ahead",
                "invoice_offer",
                "make_advance",
                values={"paid_from": bank, "advance_account": ahead},
            )
            held.ids["advance"] = str(_offer(ctx, advance).advance_id)
        with cast.acting(*HEAD) as ctx:
            act(ctx, held, f"{key}:paid-ahead", "advance", "supplier_advance", "pay")
        with cast.acting(*_CLERK) as ctx:
            act(
                ctx,
                held,
                f"{key}:refuse",
                "refused",
                "invoice_offer",
                "refuse",
                values={"refused_because": "Nobody ordered this work."},
            )

        # 7. the advance comes off the visit's bill; booked, that one first,
        # and the other bill paid by two other people
        with cast.acting(*ACCOUNTANT) as ctx:
            act(
                ctx,
                held,
                f"{key}:take-off",
                "visit_bill",
                "supplier_bill",
                "advances",
                values={"choice": "take_off"},
            )
        for bill in ("visit_bill", "bill"):
            with cast.acting(*ACCOUNTANT) as ctx:
                act(ctx, held, f"{key}:book:{bill}", bill, "supplier_bill", "book")
        with cast.acting(*_CLERK) as ctx:
            make(
                ctx,
                held,
                f"{key}:payment",
                "payment",
                "supplier_payment",
                given={
                    "supplier": str(company),
                    "currency_code": "NGN",
                    "paid_from_account": bank,
                },
                lines={
                    "supplier_payment_line": [
                        {"bill": held.ids["bill"], "pay": str(_NET)}
                    ]
                },
            )
        with cast.acting(*HEAD) as ctx:
            approve_payment(ctx, held, f"{key}:yes")
        with cast.acting(*_SECOND_HEAD) as ctx:
            said = by_hand(ctx, held)
            act(
                ctx,
                held,
                f"{key}:pay",
                "payment",
                "supplier_payment",
                "pay",
                values=said,
            )

    # 8. their application reads what became of each of THEIR invoices
    cast.run_job("payables", "invoice_answers")
    with cast.acting(*_CLERK) as ctx:
        numbers = {
            theirs_id: ctx.db.get(SupplierBill, _offer(ctx, theirs_id).bill_id).number
            for theirs_id in (invoice, for_visits)
        }
        paid_ahead = ctx.db.get(SupplierAdvance, UUID(held.ids["advance"])).number
    theirs = connection_key(
        cast,
        held,
        f"{key}:key",
        invoice_offers.READ_SCOPE,
        application=_THEIRS,
    )
    with reading(cast, invoice_offers.RESOURCE, theirs) as other:
        answers = {row["invoice"]: row for row in other.changes()}
    for theirs_id, number in numbers.items():
        answer = answers[theirs_id]
        assert answer["state"] == "paid", answer
        assert answer["bill"] == number and answer["approval"] == 1, answer
        assert Decimal(answer["paid"]) == _NET, answer
        assert Decimal(answer["open"]) == 0, answer
    answer = answers[advance]
    assert answer["state"] == "paid" and answer["bill"] == paid_ahead, answer
    assert Decimal(answer["paid"]) == _NET, answer
    assert Decimal(answer["ahead_left"]) == 0, answer
    answer = answers[refused]
    assert answer["state"] == "refused", answer
    assert answer["why"] == "Nobody ordered this work.", answer
    assert answer["bill"] is None, answer


def _vendor(ctx, other_id: str) -> SupplierOffer:  # type: ignore[no-untyped-def]
    ctx.db.expire_all()
    return ctx.db.scalars(
        select(SupplierOffer).where(
            SupplierOffer.tenant_id == ctx.tenant_id,
            SupplierOffer.other_id == other_id,
        )
    ).one()


def _offer(ctx, other_id: str) -> InvoiceOffer:  # type: ignore[no-untyped-def]
    ctx.db.expire_all()
    return ctx.db.scalars(
        select(InvoiceOffer).where(
            InvoiceOffer.tenant_id == ctx.tenant_id,
            InvoiceOffer.other_id == other_id,
        )
    ).one()
