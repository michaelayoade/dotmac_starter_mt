"""A bill and an advance ask their order's state (D-1688), and what stands on
an order holds its cancel (D-1689). Written from the form; not run."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.commands import DONE, Answer, Key
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import actions, approving, bank_link, contractor_portal, match
from dotmac_payables.contracts import Conflict, InvalidAmount, InvalidTransition
from dotmac_procurement import commitments, ports, receiving
from dotmac_procurement.contracts import PurchaseOrderStatus
from sqlalchemy.dialects import postgresql

TENANT = uuid4()
SUPPLIER = uuid4()
_WRONG = ("draft", "pending_approval", "cancelled")


def _facts(status: str) -> match.OrderLineFacts:
    return match.OrderLineFacts(
        order_id=uuid4(),
        supplier_refs=(str(SUPPLIER),),
        currency_code="NGN",
        ordered=Decimal(10),
        received=Decimal(10),
        unit_price=Decimal(100),
        status=status,
    )


def _ordered(monkeypatch: pytest.MonkeyPatch, *states: str) -> list[UUID]:
    found = {uuid4(): _facts(status) for status in states}
    monkeypatch.setattr(match, "_orders", lambda db, tenant, ids: found)
    monkeypatch.setattr(match, "_seen", None)
    return list(found)


@pytest.mark.parametrize(
    "status", ["approved", "partially_received", "received", "closed"]
)
def test_a_bill_is_taken_on_these_states(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    lines = _ordered(monkeypatch, status)
    assert match.why_not_billed(None, TENANT, lines) == ""


@pytest.mark.parametrize("status", _WRONG)
def test_no_bill_on_these_states(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    lines = _ordered(monkeypatch, status)
    assert match.why_not_billed(None, TENANT, lines)


def test_one_wrong_order_of_two_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _ordered(monkeypatch, "approved", "cancelled")
    assert "cancelled" in match.why_not_billed(None, TENANT, lines)


def test_a_bill_without_an_order_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(match, "_orders", None)
    assert match.why_not_billed(None, TENANT, []) == ""


@pytest.mark.parametrize("status", _WRONG)
@pytest.mark.parametrize("excess_approved", [False, True])
def test_the_match_refuses_before_the_ceiling(
    monkeypatch: pytest.MonkeyPatch, status: str, excess_approved: bool
) -> None:
    (line_id,) = _ordered(monkeypatch, status)
    monkeypatch.setattr(match, "resolve", lambda db, spec, **said: "show")
    line = SimpleNamespace(order_line_id=line_id)
    db = SimpleNamespace(scalars=lambda query: [line])
    with pytest.raises(InvalidTransition, match="order of this bill"):
        match.check_match(
            db,
            tenant_id=TENANT,
            invoice=SimpleNamespace(id=uuid4()),
            explanation="agreed by phone",
            excess_approved=excess_approved,
        )


def _advance(**said: object) -> SimpleNamespace:
    given = {"purchase_order": uuid4(), "supplier": SUPPLIER, "currency_code": "NGN"}
    return SimpleNamespace(**given | said)


def _standing(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    found = match.OrderStanding((str(SUPPLIER),), "NGN", status)
    monkeypatch.setattr(match, "_standing", lambda db, tenant, order: found)


@pytest.mark.parametrize("status", ["approved", "partially_received"])
def test_an_advance_is_paid_on_these_states(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _standing(monkeypatch, status)
    match.check_advance(None, TENANT, _advance())


@pytest.mark.parametrize("status", [*_WRONG, "received", "closed"])
def test_no_advance_on_these_states(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _standing(monkeypatch, status)
    with pytest.raises(InvalidTransition, match="no advance"):
        match.check_advance(None, TENANT, _advance())


@pytest.mark.parametrize(
    "said,refusal",
    [({"supplier": uuid4()}, Conflict), ({"currency_code": "USD"}, InvalidAmount)],
)
def test_the_advance_is_the_order_s_supplier_and_currency(
    monkeypatch: pytest.MonkeyPatch, said: dict, refusal: type
) -> None:
    _standing(monkeypatch, "approved")
    with pytest.raises(refusal):
        match.check_advance(None, TENANT, _advance(**said))


def test_an_advance_without_an_order_is_not_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(match, "_standing", None)
    match.check_advance(None, TENANT, _advance(purchase_order=None))
    with pytest.raises(InvalidTransition, match="not installed"):
        match.check_advance(None, TENANT, _advance())


@pytest.mark.parametrize("billed,refused", [("10", False), ("11", True)])
def test_a_late_bill_on_a_closed_order_still_meets_what_came_in(
    monkeypatch: pytest.MonkeyPatch, billed: str, refused: bool
) -> None:
    (line_id,) = _ordered(monkeypatch, "closed")
    monkeypatch.setattr(match, "resolve", lambda db, spec, **said: 0)
    line = SimpleNamespace(
        order_line_id=line_id,
        receipt_id=None,
        unit_price=Decimal(100),
        quantity=Decimal(billed),
        line_amount=Decimal(billed) * 100,
    )
    monkeypatch.setattr(match, "held_lines", lambda db, tenant, *where: [line])
    db = SimpleNamespace(scalars=lambda query: [line])
    invoice = SimpleNamespace(
        id=uuid4(), supplier_ref=str(SUPPLIER), currency_code="NGN"
    )
    with pytest.raises(InvalidAmount, match="received") if refused else nullcontext():
        match.check_match(db, tenant_id=TENANT, invoice=invoice)


def _bill_on(monkeypatch: pytest.MonkeyPatch, status: str) -> tuple:
    (line_id,) = _ordered(monkeypatch, status)
    bill = SimpleNamespace(
        id=uuid4(), tenant_id=TENANT, status="waiting", approval_run=str(uuid4())
    )
    lines = [SimpleNamespace(order_line=str(line_id))]
    monkeypatch.setattr(actions, "_bill_lines", lambda *given: lines)
    monkeypatch.setattr(actions, "_need_without_order", lambda *given: None)
    ctx = SimpleNamespace(tenant_id=TENANT, db=SimpleNamespace(get=lambda *given: bill))
    return ctx, bill


@pytest.mark.parametrize("status", _WRONG)
def test_nobody_is_asked_to_vote_on_a_wrong_order(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    ctx, bill = _bill_on(monkeypatch, status)
    monkeypatch.setattr(actions, "conflict_savepoint", lambda db: nullcontext())
    monkeypatch.setattr(
        actions, "run_command", lambda *given: Answer(DONE, bill.id, None, None, "")
    )
    monkeypatch.setattr(approving, "ask", lambda *a, **k: pytest.fail("asked"))
    with pytest.raises(InvalidTransition, match="order of this bill"):
        actions._ask(ctx, bill.id, key=Key("form", "ask"))


def test_a_waiting_bill_on_a_wrong_order_goes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, bill = _bill_on(monkeypatch, "cancelled")
    steps: list[str] = []
    monkeypatch.setattr(approving, "hold", lambda *given: steps.append("run"))
    monkeypatch.setattr(
        actions, "_held_bill", lambda *given: steps.append("bill") or bill
    )
    monkeypatch.setattr(actions, "_goes_back", lambda ctx, bill, reason, key: reason)
    said = actions._approve_and_book(ctx, bill.id, key=Key("form", "yes"))
    assert "cancelled" in said
    assert steps == ["run", "bill"]


@pytest.mark.parametrize("sent,asked", [("form", True), ("message", False)])
def test_what_the_bank_reports_is_recorded_and_not_asked(
    monkeypatch: pytest.MonkeyPatch, sent: str, asked: bool
) -> None:
    advance = _advance(
        id=uuid4(),
        tenant_id=TENANT,
        status="approved",
        reference="R1",
        number="ADV-1",
        paid=Decimal(5),
        withheld=None,
        paid_on=None,
        paid_from_account=None,
    )
    done = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
    ctx = SimpleNamespace(
        tenant_id=TENANT,
        db=SimpleNamespace(begin_nested=lambda: done, get=lambda *given: advance),
    )
    checked: list[object] = []
    real = bank_link._Bank()
    told = SimpleNamespace(
        account_paid_from=stand_in(real.account_paid_from, lambda *a, **k: None),
        claim=stand_in(real.claim, lambda *a, **k: None),
        note_paid=stand_in(real.note_paid, lambda *a, **k: None),
    )
    monkeypatch.setattr(actions, "conflict_savepoint", lambda db: nullcontext())
    monkeypatch.setattr(
        actions, "run_command", lambda *g: Answer(DONE, advance.id, None, None, "")
    )
    monkeypatch.setattr(match, "check_advance", lambda *given: checked.append(1))
    monkeypatch.setattr(actions, "bank", lambda: told)
    monkeypatch.setattr(
        actions.references, "take", stand_in(actions.references.take, lambda *a: "k")
    )
    actions._pay_advance(ctx, advance.id, key=Key(sent, "pay"))
    assert bool(checked) is asked


def _cancel_said(
    monkeypatch: pytest.MonkeyPatch, *held: str, received: str = "0"
) -> str | None:
    monkeypatch.setattr(ports, "_holders", lambda *given: held)
    monkeypatch.setattr(commitments, "object_session", lambda row: object())
    line = SimpleNamespace(quantity_received=Decimal(received))
    locked = SimpleNamespace(all=lambda model: [line])
    return commitments._not_cancellable(
        locked, SimpleNamespace(id=uuid4(), tenant_id=TENANT)
    )


@pytest.mark.parametrize(
    "held,sentence",
    [
        ("bill BILL-12", "Bill BILL-12"),
        ("advance ADV-3", "Advance ADV-3"),
        ("contractor invoice C-7", "Contractor invoice C-7"),
        ("contractor advance C-8", "Contractor advance C-8"),
    ],
)
def test_each_holder_holds_the_cancel(
    monkeypatch: pytest.MonkeyPatch, held: str, sentence: str
) -> None:
    said = _cancel_said(monkeypatch, held)
    assert said == f"{sentence} stands on this order: take it back first."


def test_all_holders_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    said = _cancel_said(monkeypatch, "bill BILL-12", "advance ADV-3")
    assert said == (
        "Bill BILL-12 and advance ADV-3 stand on this order: take them back first."
    )


def test_once_each_is_taken_back_the_order_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _cancel_said(monkeypatch) is None


def test_goods_received_are_still_said_first(monkeypatch: pytest.MonkeyPatch) -> None:
    said = _cancel_said(monkeypatch, "bill BILL-12", received="1")
    assert said == "Goods of this order are received."


def test_without_payables_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ports, "_holders", None)
    line = SimpleNamespace(quantity_received=Decimal(0))
    locked = SimpleNamespace(all=lambda model: [line])
    assert commitments._not_cancellable(locked, SimpleNamespace()) is None


def _sql(query: object) -> str:
    return str(query.compile(compile_kwargs={"literal_binds": False}))


def test_what_holds_is_asked_of_waiting_and_booked_bills_and_paid_advances() -> None:
    asked: list[str] = []
    answers = iter([[], ["BILL-1"], ["BILL-2"], ["ADV-1"]])

    def scalars(query: object) -> list[object]:
        asked.append(_sql(query))
        return next(answers)

    found = match.standing_on(
        SimpleNamespace(scalars=scalars), TENANT, uuid4(), [uuid4()]
    )
    assert found == ("bill BILL-1", "bill BILL-2", "advance ADV-1")
    assert "supplier_advances.refunded" in asked[-1]


def test_an_advance_paper_given_back_in_full_holds_nothing() -> None:
    asked: list[str] = []

    def scalars(query: object) -> list[object]:
        asked.append(_sql(query))
        return []

    db = SimpleNamespace(scalars=scalars)
    assert contractor_portal.papers_on(db, TENANT, uuid4()) == ()
    invoices, advances = asked
    assert "CASE" not in invoices
    assert "CASE" in advances


def test_the_lists_and_which_are_only_to_be_read() -> None:
    from dotmac_payables import procurement_link

    assert [check.code for check in procurement_link.CHECKS] == [
        "payables.bill_on_order_not_approved",
        "payables.advance_on_order_not_approved",
        "payables.advance_of_another_order",
        "payables.advance_left_on_closed_order",
    ]
    assert [check.informs for check in procurement_link.CHECKS] == [
        False,
        False,
        False,
        True,
    ]


def test_only_an_advance_with_something_left_is_listed() -> None:
    from dotmac_payables import procurement_link

    def advance(used: str, refunded: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=uuid4(),
            created_at=None,
            paid=Decimal(100),
            used=Decimal(used),
            refunded=Decimal(refunded),
        )

    left, used_up, given_back = (
        advance("40", "0"),
        advance("100", "0"),
        advance("0", "100"),
    )
    db = SimpleNamespace(scalars=lambda query: [left, used_up, given_back])
    (row,) = procurement_link._advances_on_wrong_orders(db, TENANT)
    assert (row.record, row.amount) == (str(left.id), Decimal(60))


def test_a_booked_bill_is_listed_by_its_bill(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_payables import procurement_link

    invoice_id, bill = (
        uuid4(),
        SimpleNamespace(id=uuid4(), tenant_id=TENANT, created_at=None),
    )
    line = SimpleNamespace(
        invoice_id=invoice_id, line_amount=Decimal(100), tax_amount=Decimal(5)
    )
    monkeypatch.setattr(procurement_link, "held_lines", lambda *given: [line])
    db = SimpleNamespace(
        execute=lambda query: [(invoice_id, f"supplier_bill:{bill.id}")],
        get=lambda model, ident: bill,
    )
    (row,) = procurement_link._bills_on_wrong_orders(db, TENANT)
    assert (row.record, row.amount) == (str(bill.id), Decimal(105))


@pytest.mark.parametrize(
    "supplier,money,listed",
    [(SUPPLIER, "NGN", False), (uuid4(), "NGN", True), (SUPPLIER, "USD", True)],
)
def test_an_advance_of_another_order_is_listed(
    supplier: UUID, money: str, listed: bool
) -> None:
    from dotmac_payables import procurement_link

    order = uuid4()
    advance = SimpleNamespace(
        id=uuid4(),
        created_at=None,
        purchase_order=order,
        supplier=supplier,
        currency_code=money,
        paid=Decimal(100),
        used=None,
        refunded=None,
    )
    db = SimpleNamespace(
        scalars=lambda query: [advance],
        execute=lambda query: [(order, None, SUPPLIER, "NGN")],
    )
    found = procurement_link._advances_of_another_order(db, TENANT)
    assert bool(found) is listed


def test_approve_only_looks_at_the_order(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, bill = _bill_on(monkeypatch, "cancelled")
    seen = match._orders
    monkeypatch.setattr(match, "_seen", seen)
    monkeypatch.setattr(match, "_orders", lambda *given: pytest.fail("locked"))
    monkeypatch.setattr(approving, "hold", lambda *given: None)
    monkeypatch.setattr(actions, "_held_bill", lambda *given: bill)
    monkeypatch.setattr(actions, "_goes_back", lambda ctx, bill, reason, key: reason)
    said = actions._approve_and_book(ctx, bill.id, key=Key("form", "yes"))
    assert "cancelled" in said


def test_a_price_changed_since_the_look_books_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, bill = _bill_on(monkeypatch, "approved")
    monkeypatch.setattr(actions, "_no_longer_agrees", lambda *given: "billed at 10")
    monkeypatch.setattr(match, "orders_of", lambda *given: pytest.fail("booked"))
    with pytest.raises(InvalidTransition, match="price changed"):
        actions._make_invoice(
            ctx, bill.id, "yes", match.Drafted(), excess_approved=True
        )


def test_the_owner_holds_the_order_it_answers_for() -> None:
    asked: list[object] = []

    def scalars(query: object) -> SimpleNamespace:
        asked.append(query)
        return SimpleNamespace(one_or_none=lambda: None)

    db = SimpleNamespace(scalars=scalars)
    assert receiving.order_standing_facts(db, TENANT, uuid4()) is None
    (query,) = asked
    assert str(query.compile(dialect=postgresql.dialect())).endswith("FOR UPDATE")
    assert query.get_execution_options()["populate_existing"]
    assert "purchase_orders.tenant_id" in str(query.whereclause)


def test_the_states_are_asked_of_the_company_s_orders() -> None:
    query = receiving.orders_in_status(TENANT, (PurchaseOrderStatus.CLOSED,))
    said = _sql(query)
    assert "purchase_orders.tenant_id =" in said
    assert "purchase_orders.status IN" in said


def test_the_lists_name_the_tables_they_read_as_before() -> None:
    from dotmac_payables import procurement_link

    bills, *advances = procurement_link.CHECKS
    assert bills.tables[-1] == "mod_procurement.purchase_orders"
    assert {check.tables for check in advances} == {
        ("mod_payables.supplier_advances", "mod_procurement.purchase_orders")
    }
