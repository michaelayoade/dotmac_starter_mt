"""The presses of visit billing: draft, their invoice, the two answers and the
difference. None of them books: that stays the bill's own step.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.commands import Key
from dotmac_kernel.dataset_query import ColumnType, computed
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, Worked
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_kind import Action, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_payables import visits
from dotmac_payables.match import bound_goods
from dotmac_payables.models import SupplierVisitBill
from dotmac_payables.records import (
    FREE_STANDINGS,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
)

RIGHT: Final = visits.BILL_VISITS
_CENT: Final = Decimal("0.01")


def _word(name: str, text: str) -> LocalizedText:
    return LocalizedText(f"payables.visits.{name}", text)


_NOTHING: Final = _word("nothing", "No approved visit is ready to bill")
_SWITCHED_OFF: Final = _word("off", "Billing approved visits is switched off")
_NOT_FREE: Final = _word(
    "not_free", "This visit is not free to bill, or no company is named for it"
)
_NOT_DRAFT: Final = _word("not_draft", "Only a draft bill takes this")
_NOT_BOOKED: Final = _word(
    "not_booked", "Choose a booked bill of the contractor, not one of our sheets"
)
_TOO_SMALL: Final = _word(
    "too_small",
    "That bill is for less than the visits it would have paid: choose the bill "
    "that paid this visit",
)
_CHANGED: Final = _word(
    "changed",
    "This visit's approval changed or was taken back: look at the list again",
)
_ON_THEIRS: Final = _word(
    "on_theirs",
    "This visit is on a draft of their invoice: take it off that bill first",
)
_NOT_SAID: Final = _word(
    "not_said", "Only a visit said to be paid by a booked bill is taken back so"
)
_NOT_THEIRS: Final = _word(
    "not_theirs", "The bill is of another company or in another currency"
)
_PROJECT: Final = _word(
    "project", "Say on the bill's lines which project this visit was for"
)
_SAID_THERE: Final = _word(
    "said_there",
    "Who is paid for this visit is said in the application it came from: match "
    "the contractor there or here",
)
_NOT_CANDIDATE: Final = _word(
    "not_candidate", "The installer didn't work for that company"
)
_TAX_PARTS: Final = _word(
    "tax_parts",
    "Say the tax code here, or on the supplier together with its tax account",
)
_WHICH_LINE: Final = _word(
    "which_line",
    "Say which line of the bill is this work: the number of one of its lines",
)
_GOODS_LINE: Final = _word(
    "goods_line",
    "That line is goods the store keeps, not the visit's work: say the line for "
    "the work",
)
_ON_DIFFERENCE: Final = _word(
    "on_difference",
    "This invoice takes the place of our sheet: book it, then say It is this "
    "booked bill for the further visit",
)
_SHEET: Final = _word("sheet", "Only a booked sheet of ours with visits has one")
_WAITS: Final = _word(
    "difference_waits", "A difference bill for this sheet exists already"
)


def _lines(ctx: ListContext, bill_id: UUID) -> list[SupplierBillLine]:
    return list(
        ctx.db.scalars(
            select(SupplierBillLine)
            .where(
                SupplierBillLine.tenant_id == ctx.tenant_id,
                SupplierBillLine.bill == bill_id,
            )
            .order_by(SupplierBillLine.line)
        )
    )


def _bill(ctx: ListContext, bill_id: UUID) -> SupplierBill:
    bill = ctx.db.get(SupplierBill, bill_id, with_for_update=True)
    if bill is None or bill.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_DRAFT)
    return bill


def _draft_bill(ctx: ListContext, bill_id: UUID) -> SupplierBill:
    bill = _bill(ctx, bill_id)
    if str(bill.status) != "draft":
        raise ActionRefused(_NOT_DRAFT)
    return bill


def _on(ctx: ListContext) -> None:
    if not visits.billing_on(ctx.db, ctx.tenant_id):
        raise ActionRefused(_SWITCHED_OFF)


# ------------------------------------------------------------ bill the visits


def _preview(ctx: ListContext, groups: Sequence[visits.Group]) -> Worked:
    names = {
        row[0]: row[1]
        for row in ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id,
                Party.id.in_([g.supplier for g in groups]),
            )
        )
    }
    totals: dict[str, Decimal] = {}
    for group in groups:
        totals[group.currency] = totals.get(group.currency, Decimal(0)) + group.total
    return Worked(
        ("Contractor", "Visits", "Amount before tax", "Currency"),
        tuple(
            (
                names.get(g.supplier, ""),
                str(len(g.visits)),
                f"{g.total:.2f}",
                g.currency,
            )
            for g in groups
        ),
        tuple((f"Total {code}", total) for code, total in sorted(totals.items())),
    )


def _would_bill(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    """By reading only: the register is kept by its job and by the presses."""
    _on(ctx)
    return _preview(ctx, visits.ready(ctx.db, ctx.tenant_id))


def _as_shown(ctx: ListContext, ids: Sequence[UUID]) -> dict[UUID, tuple[Any, ...]]:
    return {
        row.id: (row.approved_at, row.approved, row.currency_code, row.supplier)
        for row in ctx.db.scalars(
            select(SupplierVisit).where(
                SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.id.in_(ids)
            )
        )
    }


def bill_visits(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """ "Bill approved visits": one draft for each contractor and currency. Only
    what was shown is billed, and of that only what still stands as shown; what
    came since waits for the next press."""
    _on(ctx)
    shown = [v for g in visits.ready(ctx.db, ctx.tenant_id) for v in g.visits]
    if not shown:
        raise ActionRefused(_NOTHING)
    confirm_worked()
    before = _as_shown(ctx, shown)
    visits.refresh(ctx.db, ctx.tenant_id)
    now = _as_shown(ctx, shown)
    groups = visits.ready(
        ctx.db,
        ctx.tenant_id,
        [v for v in shown if now.get(v) == before.get(v)],
        ticked=False,
    )
    if not groups:
        raise ActionRefused(_NOTHING)
    for group in groups:
        visits.draft(ctx.db, ctx.tenant_id, ctx.now, group)
    return groups[0].visits[0]


def bill_these(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Ticked visits, those approved before the switch and set aside too."""
    _on(ctx)
    visits.refresh(ctx.db, ctx.tenant_id)
    groups = visits.ready(ctx.db, ctx.tenant_id, [record_id])
    if not groups:
        raise ActionRefused(_NOT_FREE)
    visits.draft(ctx.db, ctx.tenant_id, ctx.now, groups[0])


def _project_kept(ctx: ListContext, bill: SupplierBill, visit: SupplierVisit) -> None:
    """The bill line is the visit's cost on its project."""
    if visit.project_id is None:
        return
    lines = _lines(ctx, bill.id)
    if any(x.project_id == visit.project_id for x in lines):
        return
    others = {r.project_id for r in visits.rows_of(ctx.db, ctx.tenant_id, bill.id)} - {
        visit.project_id
    }
    if others or any(x.project_id is not None for x in lines):
        raise ActionRefused(_PROJECT)
    for line in lines:
        line.project_id = visit.project_id


def _carrying(
    ctx: ListContext,
    visit: SupplierVisit,
    lines: Sequence[SupplierBillLine],
    values: Mapping[str, Any],
) -> UUID | None:
    """The line said to carry a project's visit; the only one says itself."""
    if visit.project_id is None:
        return None
    # goods the store keeps are costed by the store: no visit's work (D-1149)
    goods = bound_goods()
    ordered = [line.order_line for line in lines if line.order_line is not None]
    kept = (
        goods(ctx.db, ctx.tenant_id, ordered)
        if goods is not None and ordered
        else frozenset()
    )
    typed = str(values.get("work_line") or "")
    if any(
        line.order_line in kept and (len(lines) == 1 or str(line.line) == typed)
        for line in lines
    ):
        raise ActionRefused(_GOODS_LINE)
    lines = [line for line in lines if line.order_line not in kept]
    if not lines:
        raise ActionRefused(_GOODS_LINE)
    if len(lines) == 1:
        return lines[0].id
    number = values.get("work_line")
    for line in lines:
        if number and line.line == int(number):
            return line.id
    raise ActionRefused(_WHICH_LINE)


def on_invoice(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """ "This invoice is for these visits": theirs takes our draft's place."""
    bill = _draft_bill(ctx, UUID(str(values["bill"])))
    # bills before visits, the order drafting takes: our draft is locked first
    stood = ctx.db.scalar(
        select(SupplierVisit.bill_id).where(
            SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.id == record_id
        )
    )
    if stood is not None:
        ctx.db.get(SupplierBill, stood, with_for_update=True)
    visit = ctx.db.get(
        SupplierVisit, record_id, with_for_update=True, populate_existing=True
    )
    if visit is None or visit.tenant_id != ctx.tenant_id or visit.bill_id != stood:
        raise ActionRefused(_NOT_FREE)
    if visit.supplier != bill.supplier or visit.currency_code != bill.currency_code:
        raise ActionRefused(_NOT_THEIRS)
    if visit.bill_id == bill.id:
        if visit.line_id is None:  # said anew where its line has gone
            visit.carried_by = _carrying(ctx, visit, _lines(ctx, bill.id), values)
            ctx.db.flush()
        return
    said = visits.note_of(ctx.db, ctx.tenant_id, bill.id)
    if said is not None and said.difference_of is not None:
        # taken back, this bill's visits go to the paid sheet: only its own
        raise ActionRefused(_ON_DIFFERENCE)
    emptied: SupplierBill | None = None
    if visit.bill_id is not None:
        # it stands on our own draft: that line goes
        sheet = _draft_bill(ctx, visit.bill_id)
        if not sheet.visit_sheet or bill.visit_sheet:
            raise ActionRefused(_NOT_FREE)
        line = ctx.db.get(SupplierBillLine, visit.line_id)
        if line is not None:
            ctx.db.delete(line)
            ctx.db.flush()
        if not _lines(ctx, sheet.id):
            emptied = sheet
    elif visit.standing not in FREE_STANDINGS:
        raise ActionRefused(_NOT_FREE)
    held = _lines(ctx, bill.id)
    line_id = carried_by = None
    if not held:
        line = SupplierBillLine(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            bill=bill.id,
            line=1,
            description=f"Visit {visit.visit_number}, {visit.visit_day}",
            billed=Decimal(1),
            unit_price=visit.approved,
            expense_account="",
            project_id=visit.project_id,
        )
        ctx.db.add(line)
        line_id = line.id
    else:
        _project_kept(ctx, bill, visit)
        carried_by = _carrying(ctx, visit, held, values)
    visit.bill_id, visit.line_id = bill.id, line_id
    visit.carried_by = carried_by
    visit.standing = VisitStanding.DRAFTED
    ctx.db.flush()
    if emptied is not None:
        _cancel_emptied(ctx, emptied, str(bill.id))


def _cancel_emptied(ctx: ListContext, sheet: SupplierBill, why: str) -> None:
    """Who may not cancel bills leaves our empty draft: it can't be booked."""
    if ctx.can("payables.supplier_bill.cancel"):
        carry_out(
            ctx,
            SupplierBill,
            "cancel",
            sheet.id,
            key=Key("form", f"visits:{sheet.id}:{why}"),
        )


def take_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A visit put on the wrong draft comes off it and waits for a person."""
    stood = ctx.db.scalar(
        select(SupplierVisit.bill_id).where(
            SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.id == record_id
        )
    )
    if stood is None:
        raise ActionRefused(_NOT_DRAFT)
    bill = _draft_bill(ctx, stood)
    visit = ctx.db.get(
        SupplierVisit, record_id, with_for_update=True, populate_existing=True
    )
    if visit is None or visit.tenant_id != ctx.tenant_id or visit.bill_id != stood:
        raise ActionRefused(_NOT_DRAFT)
    line = (
        None if visit.line_id is None else ctx.db.get(SupplierBillLine, visit.line_id)
    )
    if line is None:
        visits.free(visit)
    else:
        ctx.db.delete(line)
    ctx.db.flush()
    if bill.visit_sheet and not _lines(ctx, bill.id):
        _cancel_emptied(ctx, bill, str(record_id))


def this_booked_bill(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """ "It is this booked bill": a bill booked without the visit being named
    paid it. Nothing is posted; the visit is not billed again."""
    bill = _bill(ctx, UUID(str(values["bill"])))  # bills before visits
    if str(bill.status) != "booked" or bill.visit_sheet:
        raise ActionRefused(_NOT_BOOKED)
    stood = ctx.db.scalar(
        select(SupplierVisit.bill_id).where(
            SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.id == record_id
        )
    )
    if stood == bill.id:
        return
    # only our own draft gives a visit up like this
    sheet = None if stood is None else _draft_bill(ctx, stood)
    if sheet is not None and not sheet.visit_sheet:
        raise ActionRefused(_ON_THEIRS)
    visit = ctx.db.get(
        SupplierVisit, record_id, with_for_update=True, populate_existing=True
    )
    if visit is None or visit.tenant_id != ctx.tenant_id or visit.bill_id != stood:
        raise ActionRefused(_NOT_FREE)
    if stood is None and visit.standing not in FREE_STANDINGS:
        raise ActionRefused(_NOT_FREE)
    if visit.supplier != bill.supplier or visit.currency_code != bill.currency_code:
        raise ActionRefused(_NOT_THEIRS)
    if not visits.approval_stands(ctx.db, ctx.tenant_id, visit, bill.supplier):
        raise ActionRefused(_CHANGED)
    # a bill can't have paid more visits than it is for
    named = sum(
        (r.approved for r in visits.rows_of(ctx.db, ctx.tenant_id, bill.id)),
        visit.approved,
    )
    net = visits.bill_for(ctx.db, bill)
    above = visits.tolerance(ctx.db, ctx.tenant_id)
    if named > _money(net * (100 + above) / 100):
        raise ActionRefused(_TOO_SMALL)
    carried_by = _carrying(ctx, visit, _lines(ctx, bill.id), values)
    if sheet is not None:
        line = ctx.db.get(SupplierBillLine, visit.line_id)
        if line is not None:
            ctx.db.delete(line)
            ctx.db.flush()
    visit.bill_id, visit.line_id = bill.id, None
    visit.carried_by = carried_by
    visit.standing = VisitStanding.BILLED
    visit.said_bill = bill.id
    _said(ctx, visit, values["how_known"])
    if sheet is not None and not _lines(ctx, sheet.id):
        _cancel_emptied(ctx, sheet, str(bill.id))


def _said(ctx: ListContext, visit: SupplierVisit, why: Any) -> None:
    visit.said_by, visit.said_at = str(ctx.actor_id), ctx.now
    visit.said_why = str(why).strip()[:250]
    ctx.db.flush()


def not_this_bill(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """ "It was not this bill": the visit waits for a person again. Nothing is
    posted, so it is taken back in a closed month too."""
    stood = ctx.db.scalar(
        select(SupplierVisit.bill_id).where(
            SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.id == record_id
        )
    )
    if stood is None:
        raise ActionRefused(_NOT_SAID)
    ctx.db.get(SupplierBill, stood, with_for_update=True)  # bills before visits
    visit = ctx.db.get(
        SupplierVisit, record_id, with_for_update=True, populate_existing=True
    )
    if (
        visit is None
        or visit.tenant_id != ctx.tenant_id
        or visit.bill_id != stood
        or visit.said_bill != stood
    ):
        raise ActionRefused(_NOT_SAID)
    visits.free(visit)
    _said(ctx, visit, values["wrong_because"])


def who_is_paid(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Where the installer works for two companies, or it could not be said."""
    visit = ctx.db.get(SupplierVisit, record_id, with_for_update=True)
    if (
        visit is None
        or visit.tenant_id != ctx.tenant_id
        or visit.bill_id is not None
        or visit.standing not in FREE_STANDINGS
    ):
        raise ActionRefused(_NOT_FREE)
    if visit.application:
        raise ActionRefused(_SAID_THERE)
    chosen = UUID(str(values["paid_company"]))
    if chosen not in visits.candidates(
        ctx.db, ctx.tenant_id, visit.installer, visit.visit_day
    ):
        raise ActionRefused(_NOT_CANDIDATE)
    visit.supplier = chosen
    if visit.standing == VisitStanding.NO_PAYEE:
        visit.standing = VisitStanding.WAITING
    ctx.db.flush()


# ------------------------------------------------------------- on the bill


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _shared(total: Decimal, weights: Sequence[Decimal]) -> list[Decimal]:
    """``total`` over the lines by their weight; the last takes the rounding."""
    whole = sum(weights, Decimal(0))
    if not weights or whole <= 0:
        return [Decimal(0)] * len(weights)
    out = [
        (total * w / whole).quantize(_CENT, rounding=ROUND_HALF_UP)
        for w in weights[:-1]
    ]
    return [*out, total - sum(out, Decimal(0))]


def _terms(ctx: ListContext, supplier: UUID) -> SupplierTerms | None:
    return ctx.db.scalar(
        select(SupplierTerms).where(
            SupplierTerms.tenant_id == ctx.tenant_id,
            SupplierTerms.supplier == supplier,
        )
    )


def _tax_parts(
    ctx: ListContext, terms: SupplierTerms | None, values: Mapping[str, Any]
) -> tuple[UUID, str]:
    code = values.get("their_tax_code") or (terms.tax_code if terms else None)
    account = terms.tax_account if terms else None
    if not code or not account:
        raise ActionRefused(_TAX_PARTS)
    return UUID(str(code)), str(account)


def _day(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def their_invoice(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Their number, date, amount and tax on our draft, which becomes theirs."""
    bill = _draft_bill(ctx, record_id)
    if not bill.visit_sheet:
        raise ActionRefused(_NOT_DRAFT)
    terms = _terms(ctx, bill.supplier)
    lines = _lines(ctx, record_id)
    prices = [x.billed * x.unit_price for x in lines]
    if values.get("their_net"):
        prices = _shared(_money(values["their_net"]), prices)
        for line, price in zip(lines, prices, strict=True):
            line.billed, line.unit_price = Decimal(1), price
    tax = _money(values.get("their_tax"))
    parts = _tax_parts(ctx, terms, values) if tax > 0 else None
    for line, share in zip(lines, _shared(tax, prices), strict=True):
        line.tax = share
        if parts is None:
            line.tax_code = line.tax_account = None
        else:
            line.tax_code, line.tax_account = parts
    billed_on = _day(values["their_date"])
    bill.supplier_number = str(values["their_number"]).strip()
    bill.billed_on = billed_on
    bill.received_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    bill.due_on = billed_on + timedelta(days=terms.payment_days if terms else 0)
    bill.visit_sheet = False
    ctx.db.flush()


def not_for_visits(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    bill = _draft_bill(ctx, record_id)
    said = visits.note(ctx.db, ctx.tenant_id, bill.id)
    said.not_for_digest = visits.content(ctx.db, ctx.tenant_id, bill.id)
    said.not_for_by, said.not_for_at = ctx.actor_id, ctx.now
    ctx.db.flush()


def earlier_not_these(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    bill = _draft_bill(ctx, record_id)
    said = visits.note(ctx.db, ctx.tenant_id, bill.id)
    said.not_for_digest = visits.earlier_digest(ctx.db, bill)
    said.not_for_by, said.not_for_at = ctx.actor_id, ctx.now
    ctx.db.flush()


def advances(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Whether what was paid ahead comes off this bill when it is booked."""
    bill = _draft_bill(ctx, record_id)
    said = visits.note(ctx.db, ctx.tenant_id, bill.id)
    said.advances_choice = str(values["choice"])
    said.advances_seen = visits.advance_total(ctx.db, ctx.tenant_id, bill)
    ctx.db.flush()


def bill_difference(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Their invoice after our sheet is booked: a bill with their number and
    their figures, and a credit that takes our sheet back. A posted bill is not
    changed."""
    sheet = _bill(ctx, record_id)
    rows = visits.rows_of(ctx.db, ctx.tenant_id, sheet.id)
    if str(sheet.status) != "booked" or not sheet.visit_sheet or not rows:
        raise ActionRefused(_SHEET)
    if ctx.db.scalar(
        select(SupplierBill.id)
        .join(SupplierVisitBill, SupplierVisitBill.bill_id == SupplierBill.id)
        .where(
            SupplierVisitBill.tenant_id == ctx.tenant_id,
            SupplierVisitBill.difference_of == sheet.id,
            SupplierBill.status.in_(("draft", "waiting", "booked")),
        )
        .limit(1)
    ):
        raise ActionRefused(_WAITS)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    terms = _terms(ctx, sheet.supplier)
    held = _lines(ctx, sheet.id)
    prices = [x.billed * x.unit_price for x in held]
    net = (
        _money(values["their_net"])
        if values.get("their_net")
        else sum(prices, Decimal(0))
    )
    tax = _money(values.get("their_tax"))
    parts = _tax_parts(ctx, terms, values) if tax > 0 else None
    # one credit takes a sheet back: a second try uses the one that stands
    before = list(
        ctx.db.scalars(
            select(SupplierCredit).where(
                SupplierCredit.tenant_id == ctx.tenant_id,
                SupplierCredit.id.in_(
                    select(SupplierVisitBill.difference_credit).where(
                        SupplierVisitBill.tenant_id == ctx.tenant_id,
                        SupplierVisitBill.difference_of == sheet.id,
                    )
                ),
            )
        )
    )
    standing = [x for x in before if str(x.status) not in ("cancelled", "reversed")]
    if standing:
        credit = standing[0]
    else:
        suffix = f"-{len(before) + 1}" if before else ""
        credit = SupplierCredit(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            supplier=sheet.supplier,
            supplier_number=f"{sheet.sheet_number}-BACK{suffix}",
            credited_on=today,
            bill=sheet.id,
            currency_code=sheet.currency_code,
            liability_account=sheet.liability_account,
            explanation=f"Their invoice takes the place of {sheet.sheet_number}",
        )
        ctx.db.add(credit)
    billed_on = _day(values["their_date"])
    bill = SupplierBill(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        supplier=sheet.supplier,
        supplier_number=str(values["their_number"]).strip(),
        billed_on=billed_on,
        received_on=today,
        currency_code=sheet.currency_code,
        liability_account=sheet.liability_account,
        sheet_number=sheet.sheet_number,
        explanation=f"Their invoice for {sheet.sheet_number}",
    )
    ctx.db.add(bill)
    ctx.db.flush()
    new_prices = _shared(net, prices)
    for line, price, share in zip(
        held, new_prices, _shared(tax, new_prices), strict=True
    ):
        if not standing:
            ctx.db.add(
                SupplierCreditLine(
                    tenant_id=ctx.tenant_id,
                    credit=credit.id,
                    line=line.line,
                    description=line.description,
                    credited=line.billed,
                    unit_price=line.unit_price,
                    tax=Decimal(0),
                    expense_account=line.expense_account,
                    project_id=line.project_id,
                )
            )
        new = SupplierBillLine(
            tenant_id=ctx.tenant_id,
            bill=bill.id,
            line=line.line,
            description=line.description,
            billed=Decimal(1),
            unit_price=price,
            tax=share,
            expense_account=line.expense_account,
            project_id=line.project_id,
        )
        if parts is not None:
            new.tax_code, new.tax_account = parts
        ctx.db.add(new)
    said = visits.note(ctx.db, ctx.tenant_id, bill.id)
    said.difference_of, said.difference_credit = sheet.id, credit.id
    ctx.db.flush()


def after_booking(ctx: ListContext, bill_id: UUID, invoice: Any, key: str) -> None:
    """In the bill's own save: the sheet's credit and the advances a person
    chose come off what the new bill owes."""
    said = visits.note_of(ctx.db, ctx.tenant_id, bill_id)
    if said is not None and said.difference_credit is not None:
        from dotmac_payables.actions import _credit_note  # actions import this

        credit = ctx.db.get(SupplierCredit, said.difference_credit)
        bill = ctx.db.get(SupplierBill, bill_id)
        assert credit is not None and bill is not None
        free = _credit_note(ctx.db, ctx.tenant_id, credit.id).available_amount
        owed = sum(
            (x.billed * x.unit_price + (x.tax or 0) for x in _lines(ctx, bill_id)),
            Decimal(0),
        )
        taken = min(Decimal(free), owed)
        if taken > 0:
            use = SupplierCreditUse(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                credit=credit.id,
                bill=bill_id,
                used_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
                currency_code=bill.currency_code,
                taken=taken,
            )
            ctx.db.add(use)
            ctx.db.flush()
            carry_out(
                ctx,
                SupplierCreditUse,
                "apply",
                use.id,
                key=Key("form", f"{key}:{use.id}"),
            )
    visits.take_off_advances(ctx, bill_id, invoice, key)


# ----------------------------------------------------------------- declared


def _status(record: Mapping[str, Any]) -> str:
    held = record.get("status")
    return str(getattr(held, "value", held)).lower()


def _free(record: Mapping[str, Any]) -> bool:
    held = record.get("standing")
    return str(getattr(held, "value", held)).lower() in FREE_STANDINGS


def _named_here(record: Mapping[str, Any]) -> bool:
    return _free(record) and not record.get("application")


def _on_list(record: Mapping[str, Any]) -> bool:
    held = record.get("standing")
    return str(getattr(held, "value", held)).lower() in (*FREE_STANDINGS, "drafted")


def _was_said(record: Mapping[str, Any]) -> bool:
    held = record.get("standing")
    billed = str(getattr(held, "value", held)).lower() == "billed"
    # a row of the list holds only listed columns, so the moment it was said
    # (D-1148); the command checks that the word itself still stands
    return billed and bool(record.get("said_at"))


def _our_draft(record: Mapping[str, Any]) -> bool:
    return _status(record) == "draft" and bool(record.get("visit_sheet"))


def _draft(record: Mapping[str, Any]) -> bool:
    return _status(record) == "draft"


def _on_draft(record: Mapping[str, Any]) -> bool:
    held = record.get("standing")
    return str(getattr(held, "value", held)).lower() == "drafted"


def _booked_sheet(record: Mapping[str, Any]) -> bool:
    return _status(record) == "booked" and bool(record.get("visit_sheet"))


def _line_field() -> ActionField:
    return ActionField(
        "work_line",
        _word("work_line", "Which line of the bill is this work"),
        kind="number",
        value_type="integer",
        min_value=1,
    )


def _their_fields() -> tuple[ActionField, ...]:
    return (
        ActionField(
            "their_number",
            _word("their_number", "Their invoice number"),
            required=True,
            max_length=120,
        ),
        ActionField(
            "their_date",
            _word("their_date", "Their invoice date"),
            kind="date",
            required=True,
        ),
        ActionField(
            "their_net",
            _word("their_net", "Amount before tax, if not as approved"),
            kind="number",
            value_type="decimal",
        ),
        ActionField(
            "their_tax",
            _word("their_tax", "Tax on it"),
            kind="number",
            value_type="decimal",
        ),
        ActionField(
            "their_tax_code",
            _word("their_code", "Tax code"),
            kind="record",
            record="tax_code",
        ),
    )


VISIT_ACTIONS: Final[tuple[Action, ...]] = (
    action(
        "bill_visits",
        _word("bill_visits", "Bill approved visits"),
        RIGHT,
        bill_visits,
        on="list",
        works_out=_would_bill,
        refusals=(_NOTHING, _SWITCHED_OFF),
        confirm=_word("bill_visits_confirm", "Make draft bills for these visits?"),
    ),
    action(
        "bill_these",
        _word("bill_these", "Bill these visits"),
        RIGHT,
        bill_these,
        applies_to=_free,
        unavailable=_NOT_FREE,
        refusals=(_NOT_FREE, _SWITCHED_OFF),
        confirm=_word("bill_these_confirm", "Make draft bills for these visits?"),
        bulk=True,
    ),
    action(
        "on_invoice",
        _word("on_invoice", "Their invoice is for these visits"),
        RIGHT,
        on_invoice,
        ask=(
            ActionField(
                "bill",
                _word("which_bill", "Supplier bill"),
                kind="record",
                record="supplier_bill",
                required=True,
            ),
            _line_field(),
        ),
        applies_to=_on_list,
        unavailable=_NOT_FREE,
        refusals=(
            _NOT_FREE,
            _NOT_DRAFT,
            _NOT_THEIRS,
            _ON_DIFFERENCE,
            _PROJECT,
            _WHICH_LINE,
            _GOODS_LINE,
        ),
        confirm=_word("on_invoice_confirm", "Their invoice pays these visits?"),
        bulk=True,
    ),
    action(
        "this_booked_bill",
        _word("this_booked_bill", "It is this booked bill"),
        RIGHT,
        this_booked_bill,
        ask=(
            ActionField(
                "bill",
                _word("which_booked_bill", "Booked bill"),
                kind="record",
                record="supplier_bill",
                required=True,
            ),
            ActionField(
                "how_known",
                _word("how_known", "How you know this bill paid it"),
                required=True,
                max_length=250,
            ),
            _line_field(),
        ),
        applies_to=_on_list,
        unavailable=_NOT_FREE,
        refusals=(
            _NOT_FREE,
            _NOT_BOOKED,
            _NOT_THEIRS,
            _TOO_SMALL,
            _CHANGED,
            _ON_THEIRS,
            _WHICH_LINE,
            _GOODS_LINE,
        ),
        confirm=_word(
            "this_booked_bill_confirm",
            "This bill has paid the visit already? It was not this bill takes it back.",
        ),
    ),
    action(
        "not_this_bill",
        _word("not_this_bill", "It was not this bill"),
        RIGHT,
        not_this_bill,
        ask=(
            ActionField(
                "wrong_because",
                _word("wrong_because", "Why it was not this bill"),
                required=True,
                max_length=250,
            ),
        ),
        applies_to=_was_said,
        unavailable=_NOT_SAID,
        refusals=(_NOT_SAID,),
    ),
    action(
        "take_off",
        _word("take_off_bill", "Take off this bill"),
        RIGHT,
        take_off,
        applies_to=_on_draft,
        unavailable=_NOT_DRAFT,
        refusals=(_NOT_DRAFT,),
        confirm=_word("take_off_confirm", "Take these visits off their draft bills?"),
        bulk=True,
    ),
    action(
        "who_is_paid",
        _word("who_is_paid", "Say who is paid"),
        RIGHT,
        who_is_paid,
        ask=(
            ActionField(
                "paid_company",
                _word("company", "Company"),
                kind="record",
                record="party",
                required=True,
            ),
        ),
        applies_to=_named_here,
        unavailable=_NOT_FREE,
        refusals=(_NOT_FREE, _NOT_CANDIDATE, _SAID_THERE),
    ),
)

BILL_VISIT_ACTIONS: Final[tuple[Action, ...]] = (
    action(
        "their_invoice",
        _word("their_invoice", "Enter their invoice"),
        RIGHT,
        their_invoice,
        ask=_their_fields(),
        applies_to=_our_draft,
        unavailable=_NOT_DRAFT,
        refusals=(_NOT_DRAFT, _TAX_PARTS),
    ),
    action(
        "not_for_visits",
        _word("not_for_visits", "Not for visits"),
        RIGHT,
        not_for_visits,
        applies_to=_draft,
        unavailable=_NOT_DRAFT,
        refusals=(_NOT_DRAFT,),
        confirm=_word(
            "not_for_visits_confirm",
            "This invoice pays no approved visit of this contractor?",
        ),
    ),
    action(
        "earlier_not_these",
        _word("earlier_not_these", "Earlier bills pay none of these visits"),
        RIGHT,
        earlier_not_these,
        applies_to=_draft,
        unavailable=_NOT_DRAFT,
        refusals=(_NOT_DRAFT,),
        confirm=_word(
            "earlier_not_these_confirm",
            "The bills named on this draft pay none of its visits?",
        ),
    ),
    action(
        "advances",
        _word("advances", "Advances"),
        RIGHT,
        advances,
        ask=(
            ActionField(
                "choice",
                _word("advances_choice", "What was paid ahead"),
                kind="select",
                required=True,
                options=(
                    ("take_off", _word("take_off", "Take it off when booked")),
                    ("leave", _word("leave", "Leave it: not for this work")),
                ),
            ),
        ),
        applies_to=_draft,
        unavailable=_NOT_DRAFT,
        refusals=(_NOT_DRAFT,),
    ),
    action(
        "bill_difference",
        _word("bill_difference", "Their invoice came: bill the difference"),
        RIGHT,
        bill_difference,
        ask=_their_fields(),
        applies_to=_booked_sheet,
        unavailable=_SHEET,
        refusals=(_SHEET, _WAITS, _TAX_PARTS),
    ),
)


def _days(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, int]:
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    return {
        row[0]: (today - company_day(db, scope.tenant_id, row[1])).days
        for row in db.execute(
            select(SupplierVisit.id, SupplierVisit.approved_at).where(
                SupplierVisit.tenant_id == scope.tenant_id, SupplierVisit.id.in_(ids)
            )
        )
    }


def _advance_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    out: dict[UUID, str] = {}
    for bill in db.scalars(
        select(SupplierBill).where(
            SupplierBill.tenant_id == scope.tenant_id,
            SupplierBill.id.in_(ids),
            SupplierBill.status == "draft",
        )
    ):
        total = visits.advance_total(db, scope.tenant_id, bill)
        if total > 0 and (
            bill.visit_sheet or visits.rows_of(db, scope.tenant_id, bill.id)
        ):
            out[bill.id] = f"{total:.2f} {bill.currency_code} paid ahead, not used"
    return out


DAYS_WAITING: Final = computed(
    "days_waiting",
    "Days since approval",
    _days,
    type=ColumnType.INTEGER,
)
UNUSED_ADVANCE: Final = computed("unused_advance", "Advance", _advance_note)

__all__ = [
    "BILL_VISIT_ACTIONS",
    "DAYS_WAITING",
    "RIGHT",
    "UNUSED_ADVANCE",
    "VISIT_ACTIONS",
    "after_booking",
]
