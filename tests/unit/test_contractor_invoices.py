"""A contractor's own invoice between two applications (D-1363): the rules of
section 4 and C1 to C7. Not run.

Two made-up applications as in the visit cases: "crm" has the work, "fin" pays.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.command_guard import told
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import (
    contractor_invoice,
    contractor_work,
    invoice_actions,
    invoice_offers,
    received,
    visit_actions,
    visits,
)
from dotmac_payables.invoice_records import (
    REFUSED_THERE,
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceOffer,
    InvoiceStatus,
    OfferState,
)
from dotmac_payables.models import (
    ContractorInvoiceShare,
    ContractorWorkShare,
    InvoiceAnswerShare,
)
from dotmac_payables.records import (
    ContractorWork,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierBillLine,
    SupplierTerms,
)
from sqlalchemy import select, update

from tests.unit.test_contractor_received import (
    _billed_there,
    _book,
    _over,
    _send,
    _World,
    world,  # noqa: F401  (the two applications)
)
from tests.unit.test_payables_supplier_payments import TENANT
from tests.unit.test_visit_billing import AT, DAY, VENDOR

BY = uuid.uuid4()
CONNECTION = uuid.uuid4()


@pytest.fixture(autouse=True)
def _stood_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(visit_actions, "company_day", lambda *a: DAY)
    monkeypatch.setattr(invoice_offers, "company_day", lambda *a: DAY)
    # nobody here is one of the contractor's own people
    monkeypatch.setattr(contractor_invoice, "_PEOPLE_OF", [])


def _both_sent(world: _World) -> list[str]:  # noqa: F811
    """Both visits approved where the work is and read where it is paid."""
    _send(world)
    contractor_invoice.contractor_work.approved(
        world.at_crm(), TENANT, world.visits.held[1]
    )
    _over(world)
    return [
        str(x.id)
        for x in world.crm.scalars(
            select(ContractorWorkShare).order_by(ContractorWorkShare.number)
        )
    ]


def _arrives(
    world: _World,  # noqa: F811
    works: list[str],
    restore: str = "",
    **said: Any,
) -> InvoiceOffer:
    record = {
        "number": "INV-7",
        "contractor": str(uuid.uuid4()),
        "billed_on": DAY.isoformat(),
        "due_on": DAY.isoformat(),
        "currency": "NGN",
        "net": "15000.00",
        "tax": "0",
        "what_for": "Two visits",
        "project": None,
        "works": works,
        "approval": 1,
        "over_reason": None,
        "answered": None,
        **said,
    }
    offer = invoice_offers.take(
        world.at_fin(),
        SimpleNamespace(
            tenant_id=TENANT,
            installation_id=CONNECTION,
            payload={
                "id": "their-1",
                "source_application": "crm",
                "restore": restore,
                "record": record,
            },
        ),
    )
    assert offer is not None
    return offer


def _ctx(world: _World) -> Any:  # noqa: F811
    return SimpleNamespace(
        db=world.at_fin(),
        tenant_id=TENANT,
        now=AT,
        actor=SimpleNamespace(id=BY),
        actor_id=BY,
        can=lambda right: True,
    )


def _press(world: _World, press: Any, offer: InvoiceOffer, **values: Any) -> None:  # noqa: F811
    with told(world.fin, "payables", "payables_services"):
        press(_ctx(world), offer.id, values)


def _said(world: _World) -> InvoiceAnswerShare:  # noqa: F811
    return world.fin.scalars(select(InvoiceAnswerShare)).one()


def test_what_arrives_waits_and_books_nothing(world) -> None:  # noqa: F811
    offer = _arrives(world, [])
    assert offer.standing == OfferState.WAITING
    assert offer.supplier == VENDOR
    assert _said(world).state == "waiting"
    assert world.fin.scalars(select(SupplierBill)).all() == []


def test_visits_not_billed_yet_are_refused(world) -> None:  # noqa: F811
    offer = _arrives(world, _both_sent(world))
    with refused_saying("Bill these visits first"):
        _press(world, invoice_offers.use_for_visits, offer)


def test_a_draft_with_more_visits_is_refused(world) -> None:  # noqa: F811
    first, _ = _both_sent(world)
    _billed_there(world)
    offer = _arrives(world, [first], net="10000.00")
    with refused_saying("Take them off it first"):
        _press(world, invoice_offers.use_for_visits, offer)
    assert offer.standing == OfferState.WAITING


def test_a_booked_sheet_with_more_visits_is_refused(world) -> None:  # noqa: F811
    first, _ = _both_sent(world)
    _book(world, _billed_there(world))
    offer = _arrives(world, [first], net="10000.00")
    with refused_saying("also pays visits"):
        _press(world, invoice_offers.use_for_visits, offer)


def test_exactly_the_visits_makes_our_draft_theirs(world) -> None:  # noqa: F811
    works = _both_sent(world)
    bill = _billed_there(world)
    offer = _arrives(world, works)
    _press(world, invoice_offers.use_for_visits, offer)
    assert (bill.supplier_number, bill.visit_sheet) == ("INV-7", False)
    assert (offer.standing, offer.bill_id) == (OfferState.ON_BILL, bill.id)
    assert (_said(world).state, _said(world).bill) == ("on_bill", bill.number)


def test_a_newer_approval_puts_a_refused_one_back(world) -> None:  # noqa: F811
    offer = _arrives(world, [])
    _press(world, invoice_offers.refuse, offer, refused_because="Wrong amount")
    assert (_said(world).state, _said(world).why) == ("refused", "Wrong amount")
    _arrives(world, [])  # the same approval again
    assert offer.standing == OfferState.REFUSED
    _arrives(world, [], approval=2, net="14000.00")
    assert offer.standing == OfferState.WAITING
    assert _said(world).approval == 2


def test_an_older_approval_changes_nothing(world) -> None:  # noqa: F811
    offer = _arrives(world, [], approval=2)
    _arrives(world, [], approval=1, net="1.00")
    assert str(offer.net).startswith("15000")


def test_billed_before_a_restore_is_never_answered_or_refused(world) -> None:  # noqa: F811
    offer = _arrives(world, [], answered="booked")
    assert offer.waits == invoice_offers.BILLED_BEFORE
    assert world.fin.scalars(select(InvoiceAnswerShare)).all() == []
    with refused_saying("billed before this database was restored"):
        _press(world, invoice_offers.refuse, offer, refused_because="No")


def test_nobody_has_it_on_a_bill_by_a_job(world) -> None:  # noqa: F811
    _arrives(world, [])
    with told(world.fin, "payables", "payables_services"):
        invoice_offers.answer(world.fin, TENANT)
    assert world.fin.scalars(select(SupplierBill)).all() == []
    assert received.any_received(world.fin, TENANT) is False


def test_an_answer_about_an_earlier_approval_is_ignored(world) -> None:  # noqa: F811
    crm = world.at_crm()
    row = ContractorInvoice(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=VENDOR,
        their_number="INV-9",
        billed_on=DAY,
        due_on=DAY,
        currency_code="NGN",
        net=100,
        what_for="Work",
        status=InvoiceStatus.APPROVED,
        approval=2,
        application="fin",
    )
    crm.add(row)
    crm.flush()
    contractor_invoice.take_answer(
        crm,
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "source_application": "fin",
                "record": {"invoice": str(row.id), "approval": 1, "state": "paid"},
            },
        ),
    )
    assert row.answer is None


# ------------------------------------- the repairs of 27 December (R1 to F1)


def _approved_there(world: _World, number: str = "INV-9", **more: Any) -> Any:  # noqa: F811
    """An invoice without visits, approved where the work is."""
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "tenant_id": TENANT,
        "supplier": VENDOR,
        "their_number": number,
        "billed_on": DAY,
        "due_on": DAY,
        "currency_code": "NGN",
        "net": 100,
        "what_for": "Work",
        "status": InvoiceStatus.APPROVED,
        "approval": 2,
        "application": "fin",
        **more,
    }
    row = ContractorInvoice(**values)
    crm = world.at_crm()
    crm.add(row)
    crm.flush()
    return row


def _bill_of(db: Any, number: str, supplier_number: str) -> SupplierBill:
    bill = SupplierBill(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        number=number,
        supplier=VENDOR,
        supplier_number=supplier_number,
        billed_on=DAY,
        received_on=DAY,
        due_on=DAY,
        currency_code="NGN",
    )
    db.add(bill)
    db.flush()
    return bill


def test_an_invoice_at_finance_holds_the_return(world) -> None:  # noqa: F811
    _approved_there(world)
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    contractor_work.bring_back(ctx, switch.id, {})  # starts returning
    assert switch.application == "fin" and switch.returning_since
    with refused_saying("Contractors' invoices still with fin"):
        contractor_work.bring_back(ctx, switch.id, {})


@pytest.mark.parametrize("state", ["off", "returning"])
def test_nothing_is_approved_or_leaves_while_the_money_leaves_from_here(
    world,  # noqa: F811
    state: str,
) -> None:
    row = _approved_there(
        world, status=InvoiceStatus.DRAFT, application=None, approval=0
    )
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    if state == "off":
        crm.delete(switch)
    else:
        switch.returning_since = AT
    crm.flush()
    locked = SimpleNamespace(actor_id=None, all=lambda model: [])
    assert "Supplier money leaves from here" in str(
        invoice_actions._approvable(locked, row)
    )
    assert crm.scalars(select(ContractorInvoiceShare)).all() == []


def test_a_gone_finance_refuses_what_it_has(world, monkeypatch) -> None:  # noqa: F811
    row = _approved_there(world)
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    ctx = _ctx(world)
    ctx.db = crm
    contractor_work.finance_gone(ctx, switch.id, {"compared": True, "why": "Closed"})
    assert (row.answer, row.answer_why) == ("refused", "Finance is gone: Closed")


def test_what_a_gone_finance_already_refused_holds_nothing(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    _approved_there(world, answer="refused")
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: {"fin"}),
    )
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    switch = contractor_work.switch(ctx.db, TENANT)
    assert switch is not None
    switch.application = None  # brought back before it went away
    ctx.db.flush()
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    with pytest.raises(ActionRefused):
        contractor_work.finance_gone(
            ctx, switch.id, {"compared": True, "why": "Closed"}
        )


def test_one_paid_in_part_keeps_its_number_when_finance_is_gone(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    """D-1467: refused, the whole could be billed and paid here again."""
    part = _approved_there(
        world,
        net=1_000_000,
        answer="part_paid",
        paid=400_000,
        withheld=0,
        open_amount=600_000,
    )
    waiting = _approved_there(world, number="INV-10")
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    ctx = _ctx(world)
    ctx.db = crm
    contractor_work.finance_gone(ctx, switch.id, {"compared": True, "why": "Closed"})
    assert waiting.answer == "refused"
    assert part.answer == "part_paid"
    # B3: the sender's list says "refused", so finance pays nothing more of it
    assert crm.get_one(ContractorInvoiceShare, part.id).answered == "refused"
    assert part.answer_why == (
        "Finance is gone: Closed. NGN 400,000.00 was paid there, NGN 600,000.00 "
        "was not: enter a bill for the rest under a number of its own"
    )


def test_an_advance_not_taken_off_holds_the_return(world) -> None:  # noqa: F811
    """A2. Nothing is asked back while finance holds money no bill has used."""
    row = _approved_there(
        world, what="advance", answer="paid", paid=300_000, ahead_left=300_000
    )
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    switch = contractor_work.switch(ctx.db, TENANT)
    assert switch is not None
    with refused_saying("not yet taken off a bill: INV-9"):
        contractor_work.bring_back(ctx, switch.id, {})
    assert switch.returning_since is None
    row.ahead_left = 0  # used up, or given back
    ctx.db.flush()
    contractor_work.bring_back(ctx, switch.id, {})
    assert switch.application is None


def test_a_gone_finance_says_what_is_left_paid_ahead(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    row = _approved_there(
        world, what="advance", answer="paid", paid=300_000, ahead_left=200_000
    )
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    switch = contractor_work.switch(ctx.db, TENANT)
    assert switch is not None
    contractor_work.finance_gone(ctx, switch.id, {"compared": True, "why": "Closed"})
    assert row.answer == "paid"
    assert row.answer_why == (
        "Finance is gone: Closed. NGN 200,000.00 paid ahead there was not taken "
        "off: take it off the next bill by hand"
    )


def test_finance_that_comes_back_changes_only_the_note(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    """A4 (D-1481): the number may be billed here by now."""
    row = _approved_there(world)
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    switch = contractor_work.switch(ctx.db, TENANT)
    assert switch is not None
    contractor_work.finance_gone(ctx, switch.id, {"compared": True, "why": "Closed"})
    contractor_invoice.take_answer(
        world.at_crm(),
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "source_application": "fin",
                "record": {
                    "invoice": str(row.id),
                    "approval": 2,
                    "state": "paid",
                    "bill": "BILL-9",
                    "paid": "100.00",
                },
            },
        ),
    )
    assert (row.answer, row.paid, row.said_here) == ("refused", None, True)
    assert row.answer_why.startswith("fin answers again and says: paid, bill BILL-9")


def test_an_offer_on_a_bill_its_sender_refused_is_marked(world) -> None:  # noqa: F811
    offer = _arrives(world, [])
    bill = uuid.uuid4()
    # by the row, as its press moves it: a bulk update() of a state is refused
    held = world.fin.get(InvoiceOffer, offer.id)
    held.standing, held.bill_id = OfferState.ON_BILL, bill
    world.fin.flush()
    world.fin.expire_all()
    assert _arrives(world, [], answered="refused").waits == REFUSED_THERE
    said = received._refused_there(world.at_fin(), TENANT, InvoiceOffer.bill_id, [bill])
    assert said.startswith("crm now says it refused invoice INV-7")
    # approved there anew: it is paid as any other
    assert _arrives(world, [], approval=2).waits is None


@pytest.mark.parametrize("waiting", [True, False], ids=["waiting", "new"])
def test_a_paper_its_sender_refused_is_not_billed_here(
    world,  # noqa: F811
    waiting: bool,
) -> None:
    """B1 (D-1481): finance restored to before its bill, or none made yet."""
    if waiting:
        _arrives(world, [])
    offer = _arrives(world, [], answered="refused")
    assert (offer.standing, offer.waits) == (OfferState.WAITING, REFUSED_THERE)
    # the way out: refused here, then approved there anew
    _press(world, invoice_offers.refuse, offer, refused_because="Ended there")
    assert _arrives(world, [], approval=2).waits is None


def test_one_already_refused_here_is_not_marked(world) -> None:  # noqa: F811
    offer = _arrives(world, [])
    _press(world, invoice_offers.refuse, offer, refused_because="Not ours")
    assert _arrives(world, [], answered="refused").waits is None


def test_the_visits_of_an_invoice_paid_in_part_say_ended(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    """C1: left "approved" there, a restored finance could bill them."""
    _send(world)
    _over(world)
    crm = world.at_crm()
    line = crm.scalars(select(ContractorWork)).one()
    invoice = _approved_there(
        world, answer="part_paid", paid=50, withheld=0, open_amount=50
    )
    crm.add(
        ContractorInvoiceWork(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            invoice=invoice.id,
            line=1,
            work=line.id,
        )
    )
    crm.flush()
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    ctx = _ctx(world)
    ctx.db = world.at_crm()
    switch = contractor_work.switch(ctx.db, TENANT)
    assert switch is not None
    contractor_work.finance_gone(ctx, switch.id, {"compared": True, "why": "Closed"})

    assert (line.answer, line.rest_here) == ("part_paid", True)
    assert world.at_crm().get_one(ContractorWorkShare, line.id).state == "ended"
    _over(world)
    fin = world.at_fin()
    visits.refresh(fin, TENANT)
    assert not visits.ready(fin, TENANT)


def test_a_paper_billed_here_is_not_approved(world) -> None:  # noqa: F811
    row = _approved_there(
        world, status=InvoiceStatus.DRAFT, application=None, approval=0
    )
    _bill_of(world.at_crm(), "BILL-1", "inv 9")
    locked = SimpleNamespace(actor_id=None, all=lambda model: [])
    assert invoice_actions._approvable(locked, row) == (
        "It is on bill BILL-1 here already."
    )


def test_a_sent_paper_is_not_billed_here(world) -> None:  # noqa: F811
    row = _approved_there(world)
    with pytest.raises(ConflictError, match="It was sent to fin"):
        _bill_of(world.at_crm(), "BILL-2", "INV-9")
    world.crm.rollback()
    assert row is not None


def test_numbers_that_start_again_are_once_a_year(world) -> None:  # noqa: F811
    crm = world.at_crm()
    terms = crm.scalars(
        select(SupplierTerms).where(SupplierTerms.supplier == VENDOR)
    ).one()
    terms.number_restarts_yearly = True
    crm.flush()
    _approved_there(world, "7", billed_on=DAY.replace(year=DAY.year - 1))
    _approved_there(world, "7")
    with pytest.raises(ConflictError, match="is here already"):
        _approved_there(world, "7")


def test_this_bill_needs_the_visits_on_it(world) -> None:  # noqa: F811
    works = _both_sent(world)
    offer = _arrives(world, works)
    bill = _bill_of(world.at_fin(), "BILL-5", "INV-7")
    with refused_saying("are not on bill BILL-5"):
        _press(world, invoice_offers.this_bill, offer, bill=str(bill.id))


def test_money_paid_ahead_is_asked_without_visits(world, monkeypatch) -> None:  # noqa: F811
    offer = _arrives(world, [])
    _press(world, invoice_offers.draft_bill, offer, account=str(uuid.uuid4()))
    monkeypatch.setattr(
        visits,
        "advance_total",
        stand_in(visits.advance_total, lambda *a: Decimal(300000)),
    )
    bill = world.at_fin().get(SupplierBill, offer.bill_id)
    assert "paid ahead" in str(visits.why_not_booked(world.fin, bill))


def test_a_restored_sender_counts_whatever_its_number(world) -> None:  # noqa: F811
    offer = _arrives(world, [], restore="a", approval=2)
    _arrives(world, [], restore="b", approval=1, net="14000.00")
    assert (offer.approval, str(offer.net)[:5]) == (1, "14000")
    assert _said(world).approval == 1


def test_the_same_number_after_a_restore_is_read(world) -> None:  # noqa: F811
    offer = _arrives(world, [], restore="a")
    _arrives(world, [], restore="b", net="14000.00")
    assert str(offer.net).startswith("14000")


def test_on_a_bill_the_number_is_taken_over(world) -> None:  # noqa: F811
    offer = _arrives(world, [], restore="a", approval=2)
    _press(world, invoice_offers.draft_bill, offer, account=str(uuid.uuid4()))
    _arrives(world, [], restore="b", approval=1, net="14000.00")
    assert str(offer.net).startswith("15000")  # the bill and its content stay
    assert (offer.approval, _said(world).approval) == (1, 1)
    assert offer.note


def test_files_not_arrived_hold_every_bill_press(world) -> None:  # noqa: F811
    offer = _arrives(world, [], files=[{"id": "f1"}])
    with refused_saying("have not arrived"):
        _press(world, invoice_offers.draft_bill, offer, account=str(uuid.uuid4()))


def test_a_file_gone_while_in_draft_is_asked_again_after_a_new_approval(
    world,  # noqa: F811
) -> None:
    offer = _arrives(world, [], files=[{"id": "f1"}, {"id": "f2"}])
    offer.files_taken = {"f1": str(uuid.uuid4()), "f2": ""}
    offer.file_note = "A file is no longer there"
    kept = offer.files_taken["f1"]
    _arrives(world, [], files=[{"id": "f1"}, {"id": "f2"}], approval=2)
    assert offer.files_taken == {"f1": kept}
    assert offer.file_note is None


def test_files_leave_only_while_approved(world) -> None:  # noqa: F811
    row = _approved_there(world)
    crm = world.crm
    sent = SimpleNamespace(id=row.id, approval=2)
    assert contractor_invoice._leaves(crm, TENANT, sent)
    sent.approval = 1
    assert not contractor_invoice._leaves(crm, TENANT, sent)
    sent.approval = 2
    row.status = InvoiceStatus.DRAFT
    crm.flush()
    assert not contractor_invoice._leaves(crm, TENANT, sent)


def test_only_a_refused_one_is_taken_back(world) -> None:  # noqa: F811
    row = _approved_there(world)
    assert "ask them to refuse" in str(invoice_actions._refused_there(None, row))
    row.answer = "refused"
    assert invoice_actions._refused_there(None, row) is None


# ------------------- the SIXTY-SIXTH's cases asked for before switching on


@pytest.mark.parametrize("sheet_paid", [True, False])
def test_a_booked_sheet_with_tax_on_top(
    world,  # noqa: F811
    monkeypatch,
    sheet_paid: bool,
) -> None:
    """Sheet 15,000 and their bill for the difference of 1,125 tax: what was
    paid is counted over both."""
    works = _both_sent(world)
    sheet = _billed_there(world)
    fin = world.at_fin()
    extra = _bill_of(fin, "BILL-9", "INV-9X")
    fin.add(
        SupplierBillLine(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            bill=extra.id,
            line=1,
            description="Their invoice",
            billed=Decimal(1),
            unit_price=Decimal(15000),
            tax=Decimal(1125),
            expense_account=str(uuid.uuid4()),
        )
    )
    fin.flush()
    on_sheet = SimpleNamespace(
        id=str(uuid.uuid4()),
        outstanding_amount=Decimal(0 if sheet_paid else 15000),
    )
    on_extra = SimpleNamespace(id=str(uuid.uuid4()), outstanding_amount=Decimal(1125))
    monkeypatch.setattr(
        received,
        "_owed_on",
        lambda db, tenant, bill: [on_sheet if bill == sheet.id else on_extra],
    )
    monkeypatch.setattr(
        visits,
        "note_of",
        stand_in(visits.note_of, lambda *a: SimpleNamespace(difference_of=sheet.id)),
    )
    if sheet_paid:
        advance = SupplierAdvance(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            supplier=VENDOR,
            paid_on=DAY,
            currency_code="NGN",
            paid=Decimal(15000),
            paid_from_account=str(uuid.uuid4()),
            advance_account=str(uuid.uuid4()),
        )
        fin.add(advance)
        fin.flush()
        fin.add(
            SupplierAdvanceUse(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                advance=advance.id,
                obligation=str(on_sheet.id),
                used_on=DAY,
                currency_code="NGN",
                taken=Decimal(15000),
                status="applied",
            )
        )
        fin.flush()
    said = invoice_offers._amounts(fin, TENANT, extra)
    assert (said["billed"], said["tax"]) == (Decimal(15000), Decimal(1125))
    assert said["paid"] == Decimal(15000 if sheet_paid else 0)
    assert said["open_amount"] == Decimal(1125 if sheet_paid else 16125)
    assert said["state"] == ("part_paid" if sheet_paid else "booked")
    assert works


def test_a_draft_bill_with_a_tax_code(world, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(
        visit_actions,
        "_tax_parts",
        stand_in(visit_actions._tax_parts, lambda *a: ("VAT", "made-up-account")),
    )
    offer = _arrives(world, [], tax="1125.00")
    _press(
        world,
        invoice_offers.draft_bill,
        offer,
        account=str(uuid.uuid4()),
        their_tax_code=str(uuid.uuid4()),
    )
    line = world.fin.scalars(select(SupplierBillLine)).one()
    assert (line.tax, line.tax_code, line.tax_account) == (
        Decimal("1125.00"),
        "VAT",
        "made-up-account",
    )


@pytest.mark.parametrize("over", ["cancelled", "reversed"])
def test_after_its_bill_is_gone_it_waits_again(
    world,  # noqa: F811
    over: str,
) -> None:
    offer = _arrives(world, [])
    _press(world, invoice_offers.draft_bill, offer, account=str(uuid.uuid4()))
    with refused_saying("Cancel or reverse bill"):
        _press(world, invoice_offers.undo, offer)
    world.fin.execute(
        update(SupplierBill).where(SupplierBill.id == offer.bill_id).values(status=over)
    )
    world.fin.expire_all()
    _press(world, invoice_offers.undo, offer)
    assert (offer.standing, offer.bill_id) == (OfferState.WAITING, None)
    assert _said(world).state == "waiting"


def test_more_than_approved_says_why_on_the_bill(world) -> None:  # noqa: F811
    works = _both_sent(world)
    bill = _billed_there(world)
    offer = _arrives(world, works, net="16000.00", over_reason="More cable")
    _press(world, invoice_offers.use_for_visits, offer)
    assert "More than approved: More cable" in str(bill.explanation)


def test_this_bill_with_its_visits_on_it(world) -> None:  # noqa: F811
    works = _both_sent(world)
    bill = _billed_there(world)
    world.fin.execute(
        update(SupplierBill)
        .where(SupplierBill.id == bill.id)
        .values(supplier_number="INV-7")
    )
    world.fin.expire_all()
    offer = _arrives(world, works)
    _press(world, invoice_offers.this_bill, offer, bill=str(bill.id))
    assert (offer.standing, offer.bill_id) == (OfferState.ON_BILL, bill.id)
