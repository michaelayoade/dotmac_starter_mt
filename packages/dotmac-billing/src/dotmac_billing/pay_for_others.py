"""One payment a payer makes for several customers: the list and what it holds.

The list says which invoice of which customer gets how much. Recording it holds
exactly that on the payer's account, one hold per line, in the save that takes
the money; nothing is booked on a customer here. Money the bank takes back lets
the hold go and leaves the line out. What lies unused on a customer's part (a
credit note, or money taken off its invoice) goes back to the payer by the same
task, whether or not the agreement still stands. Staff only, and only while the customer
agreed and the company has paying for others switched on.

Composed with the customer module (`account_pages`).
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.action_preview import Worked, confirm_worked
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import told
from dotmac_kernel.commands import Answer, Key, run_command
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    Use,
    action,
    choice,
    currency,
    day,
    helped,
    kept,
    kind,
    link,
    none,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import quantity as exact
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ActionRefused, FieldErrors, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_actions import Step, actions_of, carried_by, carry_out
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import event, select
from sqlalchemy.orm import Mapped, Session, object_session

from dotmac_billing import (
    account_kind,  # noqa: F401  (billing_account)
    holds,
    invoice_page,  # noqa: F401  (billing_invoice)
    models,
    money_buttons,
    passing,
)
from dotmac_billing.account_holder import customer_name, customer_names
from dotmac_billing.carried import answered
from dotmac_billing.declared import OTHERS_TABLES, PAYERS_POINT
from dotmac_billing.declared import core as module
from dotmac_billing.models import SCHEMA
from dotmac_billing.money_buttons import NUMBERING
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_billing.spread_chosen import open_to_pay

_LOG: Final = logging.getLogger(__name__)
#: Billing's writer of its money tables, as its manifest names it.
_WRITER: Final = "billing's commands"
_GONE: Final = "No longer open"
_FAILED: Final = "Couldn't be paid"
_LESS: Final = "Less was open, or less money was free, than chosen"
HELD_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("billing"),
    key="payment_for_others_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=30,
    label="Days a line of a payment for others is held if it can't be paid",
)
register_specs([HELD_DAYS])
LEFT_OUT_NOTICE: Final = NoticeDeclaration(
    code="billing.payment_for_others_left_out",
    label="A part of a payment for others was not paid",
    variables=("invoice", "amount", "why"),
    audiences=("recipient", "staff"),
    outside=("recipient",),
    sample={"invoice": "INV-000001", "amount": "NGN 1,000.00", "why": _GONE},
)
LEFT_OUT_TEXTS: Final = (
    MessageText(
        LEFT_OUT_NOTICE.code,
        "Invoice {invoice} was not paid",
        "{amount} for invoice {invoice} was left out of a payment for others. {why}",
    ),
)
SHORT_NOTICE: Final = NoticeDeclaration(
    code="billing.payment_for_others_short",
    label="A part of a payment for others was paid with less than chosen",
    variables=("invoice", "amount", "paid"),
    audiences=("recipient", "staff"),
    outside=("recipient",),
    sample={"invoice": "INV-000001", "amount": "NGN 1,000.00", "paid": "NGN 750.00"},
)
GIVEN_BACK_NOTICE: Final = NoticeDeclaration(
    code="billing.payment_for_others_given_back",
    label="Money paid for another is the payer's again",
    variables=("invoice", "amount"),
    audiences=("recipient", "staff"),
    outside=("recipient",),
    sample={"invoice": "INV-000001", "amount": "NGN 400.00"},
)
RIGHT: Final = "billing.payment.for_others"
#: Held by nobody: the task's own.
FINISH: Final = "billing.payment_for_others.finish"
#: The kind of thing a hold of this module is for; its id is the line's.
SOURCE_KIND: Final = "payment_for_others"
#: One payment names at most so many customers.
MOST_CUSTOMERS: Final = 200


def _payers() -> Any:
    """Whoever keeps who pays for whom; ``None``: nobody, so nothing is paid for."""
    try:
        found = active_contributions(PAYERS_POINT)
    except ContributionError:
        return None
    return next((e.target for e in found if getattr(e, "target", None)), None)


def _on(db: Any, tenant_id: UUID) -> bool:
    kept = _payers()
    return kept is not None and kept.on(db, tenant_id)


def _agreed(db: Any, tenant_id: UUID, payer: UUID, customer: UUID) -> bool:
    kept = _payers()
    return kept is not None and kept.agreed(db, tenant_id, payer, customer)


def _agreed_locked(db: Any, tenant_id: UUID, payer: UUID, customer: UUID) -> bool:
    """As `_agreed`, holding the agreement so that ending it waits for this save."""
    kept = _payers()
    return kept is not None and kept.agreed(db, tenant_id, payer, customer, lock=True)


class ListState(enum.StrEnum):
    DRAFT = "draft"
    WAITING = "waiting"
    ENDED = "ended"


class PartState(enum.StrEnum):
    CHOSEN = "chosen"
    WAITING = "waiting"
    PAID = "paid"
    LEFT_OUT = "left_out"
    TAKEN_BACK = "taken_back"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.payment_for_others.{code}", english)


OFF: Final = _word("off", "Paying for others is not offered")
NOT_AGREED: Final = _word("not_agreed", "That customer has not agreed to be paid for")
NOT_OPEN: Final = _word("not_open", "That invoice is not open")
TOO_MUCH: Final = _word("too_much", "More than is open on the invoice")
NOT_EXACT: Final = _word("not_exact", "Not an amount of this currency")
OTHER_CURRENCY: Final = _word("currency", "That invoice is in another currency")
OWN_INVOICE: Final = _word("own", "The payer's own invoice is paid as usual")
ON_ANOTHER: Final = _word("waiting", "That invoice already waits on a payment")
NOT_PAID: Final = _word("not_paid", "That line has no paid part")
NO_LINES: Final = _word("no_lines", "Choose at least one invoice")
TOO_MANY: Final = _word("too_many", "Too many customers for one payment")
NOT_ENOUGH: Final = _word("not_enough", "Not enough unused money on the account")
FIXED: Final = _word("fixed", "The list is no longer a draft")
PAYER_FIXED: Final = _word("payer_fixed", "The payer of a list is not changed")
WORDS: Final = (
    OFF,
    NOT_AGREED,
    NOT_OPEN,
    TOO_MUCH,
    NOT_EXACT,
    OTHER_CURRENCY,
    OWN_INVOICE,
    ON_ANOTHER,
    NO_LINES,
    TOO_MANY,
    NOT_ENOUGH,
    NOT_PAID,
    FIXED,
    PAYER_FIXED,
)

_LINE: Final = Use.LIST | Use.PAGE | Use.FORM
_SEEN: Final = Use.LIST | Use.PAGE


def _works_record(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    found = _ready(ctx, UUID(record_id))
    _, money, _ = money_buttons._payment_asked(ctx, found.payer.id, values)
    if money.amount < found.total:
        raise ActionRefused(NOT_ENOUGH)
    return _preview(ctx, found, ("Stays unused", money.amount - found.total))


def _works_hold(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    found = _ready(ctx, UUID(record_id))
    free = _free(ctx, found.payer.id)
    if free < found.total:
        raise ActionRefused(NOT_ENOUGH)
    return _preview(ctx, found, ("Stays unused", free - found.total))


class PaymentForOthers(Record):
    """What one payer pays for which customers."""

    __tablename__ = "payments_for_others"
    __kind__ = kind(
        "payment_for_others",
        "Payment for others",
        read="billing.payment_for_others.read",
        change=RIGHT,
        lifecycle=steps(
            "status",
            start=ListState.DRAFT,
            actions=(
                action(
                    "record",
                    "Record the payment and hold",
                    right=RIGHT,
                    from_states=(ListState.DRAFT,),
                    to=ListState.WAITING,
                    ask={
                        "amount": exact("Amount"),
                        "paid_on": day("Paid on"),
                        "reference": text("Reference", 120),
                        "paid_into": helped(
                            text("Paid into", 100),
                            "The bank account's code, or 'not known'",
                        ),
                        "another_payment": text(
                            "Why it is another payment (if it looks like one)", 200
                        ),
                        "other_money": text(
                            "Why it is other money than the booked bank line", 200
                        ),
                        "after_bounce_why": text(
                            "Why, without a bank line (after a bounce)", 200
                        ),
                    },
                    optional=(
                        "paid_into",
                        "another_payment",
                        "other_money",
                        "after_bounce_why",
                    ),
                    works_out=_works_record,
                    undone_by="end",
                ),
                action(
                    "hold",
                    "Hold money already received",
                    right=RIGHT,
                    from_states=(ListState.DRAFT,),
                    to=ListState.WAITING,
                    works_out=_works_hold,
                    undone_by="end",
                ),
                action(
                    "take_back",
                    "Take one part back",
                    right=RIGHT,
                    from_states=(ListState.WAITING, ListState.ENDED),
                    ask={"line_number": whole("Line")},
                    reason=True,
                    warns="The customer's invoice is open again and the money is "
                    "the payer's.",
                    undone_by="can't be undone: make a new list",
                ),
                # no line waits: the task finishes the list
                action(
                    "finish",
                    "Finish",
                    right=FINISH,
                    from_states=(ListState.WAITING,),
                    to=ListState.ENDED,
                    job_only=True,
                    warns="A finished list is not opened again.",
                    undone_by="can't be undone, because a finished list is not "
                    "opened again; a new payment is a new list",
                ),
                action(
                    "end",
                    "End",
                    right=RIGHT,
                    from_states=(ListState.DRAFT, ListState.WAITING),
                    to=ListState.ENDED,
                    reason=True,
                    warns="End this? What waits is not paid; the money stays unused.",
                    undone_by="can't be undone: make a new list",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="note",
        no_export="not yet an account of anything paid",
        no_import="a list is typed",
        no_own_fields="what a list pays is said by its lines",
        ends=kept("A list is taken back or ended; it stays."),
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_payments_for_others_id"),
        {"schema": SCHEMA},
    )

    billing_account_id: Mapped[UUID] = link(
        "billing_account", "Payer's account", uses=_LINE | Use.FILTER
    )
    currency_code: Mapped[str] = currency("Currency", uses=_SEEN)
    note: Mapped[str] = text("Note", 200, uses=_LINE | Use.SEARCH)
    status: Mapped[ListState] = choice(
        "Status", ListState, default=ListState.DRAFT, uses=_SEEN | Use.FILTER
    )


class PaymentForOthersLine(Record):
    __tablename__ = "payment_for_others_lines"
    __kind__ = kind(
        "payment_for_others_line",
        "Payment for others line",
        read="billing.payment_for_others.read",
        change=RIGHT,
        lifecycle=none("its list's"),
        sees=THROUGH_PARENT,
        parent="list_id",
        numbered=True,
        line="line_number",
        title="why",
        no_export="not yet an account of anything paid",
        no_import="a list is typed",
        no_own_fields="what a line pays is fixed by its invoice",
        ends=removed_only("while its list is still a draft"),
    )
    __table_args__ = (
        # an invoice waits on one payment at a time, whoever presses
        sa.Index(
            "uq_payment_for_others_waiting",
            "tenant_id",
            "invoice_id",
            unique=True,
            postgresql_where=sa.text("state = 'waiting'"),
            sqlite_where=sa.text("state = 'waiting'"),
        ),
        {"schema": SCHEMA},
    )

    list_id: Mapped[UUID] = link("payment_for_others", "List", uses=_LINE)
    line_number: Mapped[int] = whole("Line", uses=_SEEN)
    invoice_id: Mapped[UUID] = link("billing_invoice", "Invoice", uses=_LINE)
    amount: Mapped[Decimal] = exact("Amount", uses=_LINE)
    #: The invoice's account, kept when the line is saved.
    customer_account_id: Mapped[UUID] = link(
        "billing_account", "Customer's account", uses=_SEEN
    )
    state: Mapped[PartState] = choice(
        "State", PartState, default=PartState.CHOSEN, uses=_SEEN
    )
    why: Mapped[str | None] = text("Why", 200, uses=_SEEN)
    amount_paid: Mapped[Decimal | None] = exact("Paid", uses=_SEEN)


# ── What a line may be ───────────────────────────────────────────────────────


def _account(db: Any, tenant_id: UUID, account_id: UUID) -> Any:
    account = models.BillingAccount
    return db.scalar(
        select(account).where(account.tenant_id == tenant_id, account.id == account_id)
    )


def lines_of(db: Any, tenant_id: UUID, list_id: UUID) -> Sequence[PaymentForOthersLine]:
    line = PaymentForOthersLine
    return db.scalars(
        select(line)
        .where(line.tenant_id == tenant_id, line.list_id == list_id)
        .order_by(line.line_number)
    ).all()


def part_problem(
    ctx: ListContext, payer: Any, invoice: Any, amount: Decimal
) -> LocalizedText | None:
    """Why this payer can't pay ``amount`` of ``invoice`` now; ``None``: can."""
    if invoice.document_kind != "invoice" or invoice.issued_at is None:
        return NOT_OPEN
    if invoice.billing_account_id == payer.id:
        return OWN_INVOICE
    if invoice.currency != payer.currency:
        return OTHER_CURRENCY
    theirs = _account(ctx.db, ctx.tenant_id, invoice.billing_account_id)
    if (
        payer.customer_id is None
        or theirs.customer_id is None
        or not _agreed(ctx.db, ctx.tenant_id, payer.customer_id, theirs.customer_id)
    ):
        return NOT_AGREED
    if amount <= 0 or amount != amount.quantize(
        Decimal(1).scaleb(-invoice.minor_units)
    ):
        return NOT_EXACT
    _, room = open_to_pay(ctx, invoice)
    if room <= 0:
        return NOT_OPEN
    if amount > room:
        return TOO_MUCH
    line = PaymentForOthersLine
    if ctx.db.scalar(
        select(line.id).where(
            line.tenant_id == ctx.tenant_id,
            line.invoice_id == invoice.id,
            line.state == PartState.WAITING,
        )
    ):
        return ON_ANOTHER
    return None


class _Ready:
    def __init__(self, payer: Any, parts: list[tuple[Any, Any, Decimal]]) -> None:
        self.payer = payer
        #: ``(line, invoice, open)``
        self.parts = parts
        self.total = sum((line.amount for line, _, _ in parts), Decimal(0))


def _ready(ctx: ListContext, list_id: UUID) -> _Ready:
    """The list as it can be held now; refuses whole when any line can't."""
    head = ctx.db.get(PaymentForOthers, list_id)
    payer = _account(ctx.db, ctx.tenant_id, head.billing_account_id)
    lines = lines_of(ctx.db, ctx.tenant_id, list_id)
    if not lines:
        raise ActionRefused(NO_LINES)
    if len({line.invoice_id for line in lines}) != len(lines):
        raise ActionRefused(ON_ANOTHER)
    if len({line.customer_account_id for line in lines}) > MOST_CUSTOMERS:
        raise ActionRefused(TOO_MANY)
    parts = []
    for line in lines:
        invoice = money_buttons._row(ctx, models.BillingDocument, line.invoice_id)
        problem = part_problem(ctx, payer, invoice, line.amount)
        if problem is not None:
            raise ActionRefused(problem)
        parts.append((line, invoice, open_to_pay(ctx, invoice)[0]))
    return _Ready(payer, parts)


def _free(ctx: ListContext, account_id: UUID) -> Decimal:
    return holds.free_money(
        ctx.db, scope=TenantScope(ctx.tenant_id), account_id=account_id
    )


def _preview(ctx: ListContext, found: _Ready, last: tuple[str, Decimal]) -> Worked:
    """What the payer may see of a customer: number, open, due day."""
    places = found.payer.minor_units
    code = found.payer.currency
    rows = []
    for line, invoice, open_now in found.parts:
        theirs = _account(ctx.db, ctx.tenant_id, invoice.billing_account_id)
        rows.append(
            (
                ", ".join(
                    customer_names(ctx.db, ctx.tenant_id, {theirs.customer_id}).get(
                        theirs.customer_id, ()
                    )
                ),
                invoice.document_number,
                money_buttons._said(open_now, places),
                company_day(ctx.db, ctx.tenant_id, invoice.due_at).isoformat()
                if invoice.due_at
                else "",
                money_buttons._said(line.amount, places),
                money_buttons._said(open_now - line.amount, places),
            )
        )
    return Worked(
        columns=("Customer", "Invoice", "Open", "Due", "Paying", "Left open"),
        rows=tuple(rows),
        totals=((f"Held {code}", found.total), (f"{last[0]} {code}", last[1])),
    )


# ── Typing the list ──────────────────────────────────────────────────────────


def _new(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not _on(ctx.db, ctx.tenant_id):
        raise ActionRefused(OFF)
    payer = _account(ctx.db, ctx.tenant_id, values["billing_account_id"])
    ctx.db.add(
        PaymentForOthers(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=ListState.DRAFT,
            currency_code=payer.currency,
            **values,
        )
    )


def _edit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(PaymentForOthers, record_id)
    if row.status != ListState.DRAFT:
        raise ActionRefused(FIXED)
    if values.get("billing_account_id", row.billing_account_id) != (
        row.billing_account_id
    ):
        raise FieldErrors({"billing_account_id": PAYER_FIXED})
    for name, value in values.items():
        setattr(row, name, value)


def _save_line(ctx: ListContext, row: PaymentForOthersLine, new: bool) -> None:
    head = ctx.db.get(PaymentForOthers, row.list_id)
    if head.status != ListState.DRAFT:
        raise ActionRefused(FIXED)
    payer = _account(ctx.db, ctx.tenant_id, head.billing_account_id)
    invoice = money_buttons._row(ctx, models.BillingDocument, row.invoice_id)
    problem = part_problem(ctx, payer, invoice, row.amount)
    if problem is not None:
        field = "amount" if problem in (TOO_MUCH, NOT_EXACT) else "invoice_id"
        raise FieldErrors({field: problem})
    row.customer_account_id = invoice.billing_account_id
    if new:
        ctx.db.add(row)


def _new_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = PaymentForOthersLine(id=record_id, tenant_id=ctx.tenant_id, **values)
    _save_line(ctx, row, True)


def _edit_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(PaymentForOthersLine, record_id)
    for name, value in values.items():
        setattr(row, name, value)
    _save_line(ctx, row, False)


@event.listens_for(PaymentForOthers, "before_delete")
def _keep_list(_mapper: Any, _connection: Any, row: PaymentForOthers) -> None:
    if row.status != ListState.DRAFT:
        raise ActionRefused(FIXED)


@event.listens_for(PaymentForOthersLine, "before_delete")
def _keep_line(_mapper: Any, _connection: Any, row: PaymentForOthersLine) -> None:
    db = object_session(row)
    head = None if db is None else db.get(PaymentForOthers, row.list_id)
    if head is not None and head.status != ListState.DRAFT:
        raise ActionRefused(FIXED)


# ── Holding, and letting go ──────────────────────────────────────────────────


def _hold(ctx: ListContext, found: _Ready, key: Key) -> None:
    """One hold a line, on the payer's account, and the lines wait."""
    for line, _, _ in found.parts:
        money_buttons._run(
            ctx,
            "billing.funding.hold",
            holds.HoldMoney(
                billing_account_id=found.payer.id,
                amount=money_buttons._money(line.amount, found.payer),
                why=holds.FOR_OTHERS,
                source_system="billing",
                source_kind=SOURCE_KIND,
                source_fact_id=str(line.id),
                source_fact_version="1",
                held_from=ctx.now,
            ),
            part=line.id.hex,
            right=RIGHT,
            press=key.value,
        )
        line.state = PartState.WAITING
    ctx.db.flush()


def _waits(ctx: ListContext, record_id: UUID) -> None:
    """The declared status of "record" and "hold", written by their own run."""
    ctx.db.get(PaymentForOthers, record_id).status = ListState.WAITING
    ctx.db.flush()


def _record(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    """The receipt and the holds are one save: either both or neither."""
    confirm_worked("record", str(record_id))
    money_buttons._lock(ctx, ctx.db.get(PaymentForOthers, record_id).billing_account_id)
    found = _ready(ctx, record_id)
    _, money, _ = money_buttons._payment_asked(ctx, found.payer.id, values)
    if money.amount < found.total:
        raise ActionRefused(NOT_ENOUGH)
    money_buttons.receive_by_hand(
        ctx,
        found.payer.id,
        {**values, "why": values.get("after_bounce_why")},
        part="receive",
        press=key.value,
    )
    _hold(ctx, found, key)
    _waits(ctx, record_id)


def _hold_received(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    confirm_worked("hold", str(record_id))
    money_buttons._lock(ctx, ctx.db.get(PaymentForOthers, record_id).billing_account_id)
    found = _ready(ctx, record_id)
    if _free(ctx, found.payer.id) < found.total:
        raise ActionRefused(NOT_ENOUGH)
    _hold(ctx, found, key)
    _waits(ctx, record_id)


def _end(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    head = ctx.db.get(PaymentForOthers, record_id)
    money_buttons._lock(ctx, head.billing_account_id)
    hold = models.FundingHold
    for line in lines_of(ctx.db, ctx.tenant_id, record_id):
        if line.state != PartState.WAITING:
            continue
        standing = ctx.db.scalar(
            select(hold.id).where(
                hold.tenant_id == ctx.tenant_id,
                hold.source_kind == SOURCE_KIND,
                hold.source_fact_id == str(line.id),
                hold.ended_at.is_(None),
            )
        )
        if standing is not None:
            money_buttons._run(
                ctx,
                "billing.funding.release",
                holds.ReleaseHeldMoney(
                    billing_account_id=head.billing_account_id,
                    hold_id=standing,
                    asked_by_holder=True,
                ),
                part=line.id.hex,
                right=RIGHT,
                press=key.value,
            )
        line.state = PartState.TAKEN_BACK
        line.why = reason[:200]
    head.status = ListState.ENDED
    ctx.db.flush()


def money_taken_back(db: Session, tenant_id: UUID, hold_id: UUID) -> None:
    """A hold let go because the bank took the money back: its line is not paid."""
    hold = models.FundingHold
    fact = db.scalar(
        select(hold.source_fact_id).where(
            hold.tenant_id == tenant_id,
            hold.id == hold_id,
            hold.source_kind == SOURCE_KIND,
        )
    )
    if fact is None:
        return  # another module's hold
    line = db.get(PaymentForOthersLine, UUID(fact))
    if line is not None and line.state == PartState.WAITING:
        with told(db, "billing", _WRITER):
            line.state = PartState.LEFT_OUT
            line.why = "The money is no longer there"
            db.flush()


def part_bounced(db: Session, tenant_id: UUID, line_ref: str, standing: Any) -> None:
    line = db.get(PaymentForOthersLine, UUID(line_ref))
    if line is None or line.tenant_id != tenant_id:
        return
    with told(db, "billing", _WRITER):
        if standing > 0:  # another payment's part stands: still paid, by less
            line.amount_paid = standing
            line.why = "Part of the payment didn't come in"
        else:
            line.state = PartState.TAKEN_BACK
            line.why = "The payment didn't come in"
        db.flush()


holds.ON_LET_GO.append(money_taken_back)
passing.ON_PART_BACK.append(part_bounced)


def _take_back(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> Answer:
    seen = ctx.db.get(PaymentForOthers, record_id)
    if seen is None or seen.tenant_id != ctx.tenant_id:
        raise ActionRefused(NOT_PAID)
    number = int(values["line_number"])
    line = next(
        (
            each
            for each in lines_of(ctx.db, ctx.tenant_id, record_id)
            if each.line_number == number and each.state == PartState.PAID
        ),
        None,
    )
    if line is None:
        raise ActionRefused(NOT_PAID)
    # not run inside a command of its own: it locks and judges the list itself
    passing.lock_accounts(
        ctx.db, ctx.tenant_id, {seen.billing_account_id, line.customer_account_id}
    )
    head = ctx.db.scalar(
        select(PaymentForOthers)
        .where(PaymentForOthers.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    line = ctx.db.scalar(
        select(PaymentForOthersLine)
        .where(
            PaymentForOthersLine.id == line.id,
            PaymentForOthersLine.state == PartState.PAID,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if line is None or head.status not in (ListState.WAITING, ListState.ENDED):
        raise ActionRefused(NOT_PAID)
    money_buttons._run(
        ctx,
        "billing.payment.take_part_back",
        passing.TakePartBack(
            billing_account_id=head.billing_account_id,
            line_ref=str(line.id),
            occurred_at=ctx.now,
            source_ref=f"take_part_back:{line.id}",
            reason=reason,
        ),
        part=line.id.hex,
        right=RIGHT,
        press=key.value,
    )
    line.state = PartState.TAKEN_BACK
    line.why = reason[:200]
    ctx.db.flush()
    return answered(ctx, PaymentForOthers, record_id)


# ── The task: one line, one save ─────────────────────────────────────────────


def _job_run(ctx: ListContext, name: str, value: Any, key: str) -> None:
    ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
    run_command(ctx, billing_commands(ports)[name], value, Key("job", key))


def _standing(db: Any, tenant_id: UUID, line_id: UUID) -> Any:
    hold = models.FundingHold
    return db.execute(
        select(hold.id, hold.held_from).where(
            hold.tenant_id == tenant_id,
            hold.source_kind == SOURCE_KIND,
            hold.source_fact_id == str(line_id),
            hold.ended_at.is_(None),
        )
    ).first()


def _release(ctx: ListContext, payer_id: UUID, line: Any) -> None:
    standing = _standing(ctx.db, ctx.tenant_id, line.id)
    if standing is not None:
        _job_run(
            ctx,
            "billing.funding.release",
            holds.ReleaseHeldMoney(
                billing_account_id=payer_id,
                hold_id=standing[0],
                asked_by_holder=True,
            ),
            f"pay_for_others:{line.id}:release",
        )


def _waiting(db: Any, tenant_id: UUID, line_id: UUID) -> Any:
    line = PaymentForOthersLine
    return db.scalar(
        select(line)
        .where(
            line.tenant_id == tenant_id,
            line.id == line_id,
            line.state == PartState.WAITING,
        )
        .with_for_update()
    )


def _ends(ctx: ListContext, line_id: UUID) -> tuple[Any, Any] | None:
    """The payer's account and the customer's, before anything is locked."""
    line = ctx.db.get(PaymentForOthersLine, line_id)
    if line is None or line.tenant_id != ctx.tenant_id:
        return None
    head = ctx.db.get(PaymentForOthers, line.list_id)
    return (
        _account(ctx.db, ctx.tenant_id, head.billing_account_id),
        _account(ctx.db, ctx.tenant_id, line.customer_account_id),
    )


def _tell(
    ctx: ListContext,
    line: Any,
    declaration: NoticeDeclaration,
    amounts: Mapping[str, Any],
    *,
    again: str = "",
    **values: str,
) -> None:
    """Say something of one line, to the payer and to staff."""
    head = ctx.db.get(PaymentForOthers, line.list_id)
    payer = _account(ctx.db, ctx.tenant_id, head.billing_account_id)
    invoice = money_buttons._row(ctx, models.BillingDocument, line.invoice_id)
    kept = _payers()
    theirs = [] if kept is None else kept.people(ctx.db, ctx.tenant_id, payer)
    staff = [p.id for p in holders(ctx.db, ctx.tenant_id, RIGHT)]
    said = {
        name: f"{payer.currency} {money_buttons._said(value, payer.minor_units)}"
        for name, value in amounts.items()
    }
    for who, people in (("payer", theirs), ("staff", staff)):
        if people:
            raise_notice(
                ctx.db,
                ctx.tenant_id,
                declaration.code,
                key=f"{declaration.code}:{line.id}:{who}{again}",
                values={"invoice": invoice.document_number, **said, **values},
                audiences={"recipient" if who == "payer" else who: list(people)},
                now=ctx.now,
            )


def _leave_out(ctx: ListContext, line: Any, why: str) -> None:
    """Let the line's money go and say so, to the payer and to staff."""
    head = ctx.db.get(PaymentForOthers, line.list_id)
    _release(ctx, head.billing_account_id, line)
    line.state, line.why = PartState.LEFT_OUT, why
    ctx.db.flush()
    _tell(ctx, line, LEFT_OUT_NOTICE, {"amount": line.amount}, why=why)


def pay_line(ctx: ListContext, line_id: UUID) -> None:
    """Pay one waiting line, or leave it out. Run again, it finds nothing
    waiting. The agreement is locked and asked again first."""
    found = _ends(ctx, line_id)
    if found is None:
        return
    payer, theirs = found
    still = _agreed_locked(ctx.db, ctx.tenant_id, payer.customer_id, theirs.customer_id)
    # the agreement, then both accounts in the order of their ids
    passing.lock_accounts(ctx.db, ctx.tenant_id, {payer.id, theirs.id})
    line = _waiting(ctx.db, ctx.tenant_id, line_id)
    if line is None:
        return
    invoice = money_buttons._row(ctx, models.BillingDocument, line.invoice_id)
    open_now, room = open_to_pay(ctx, invoice)
    if not still or invoice.issued_at is None or room <= 0:
        _leave_out(ctx, line, _GONE)
        return
    _release(ctx, payer.id, line)
    _job_run(
        ctx,
        "billing.payment.pass_on",
        passing.PassOn(
            billing_account_id=payer.id,
            to_account_id=theirs.id,
            document_id=invoice.id,
            amount=money_buttons._money(min(line.amount, room), payer),
            line_ref=str(line.id),
            occurred_at=ctx.now,
            payer_name=customer_name(ctx.db, ctx.tenant_id, payer.customer_id)[:255],
        ),
        f"pay_for_others:{line.id}",
    )
    line.state = PartState.PAID
    line.amount_paid = open_now - open_to_pay(ctx, invoice)[0]
    short = line.amount_paid < line.amount
    if short:
        line.why = _LESS
    ctx.db.flush()
    if short:
        said = {"amount": line.amount, "paid": line.amount_paid}
        _tell(ctx, line, SHORT_NOTICE, said)


def give_up(ctx: ListContext, line_id: UUID) -> None:
    """A line that could not be paid is let go once it has been held too long."""
    found = _ends(ctx, line_id)
    if found is None:
        return
    passing.lock_accounts(ctx.db, ctx.tenant_id, {one.id for one in found})
    line = _waiting(ctx.db, ctx.tenant_id, line_id)
    if line is None:
        return
    standing = _standing(ctx.db, ctx.tenant_id, line.id)
    days = resolve(ctx.db, HELD_DAYS, tenant_id=ctx.tenant_id)
    if standing is None or ctx.now - standing[1] >= timedelta(days=days):
        _leave_out(ctx, line, _FAILED)


def give_part_back(ctx: ListContext, part_id: UUID, payer_id: UUID) -> bool:
    """Give back what lies unused on one part, in one save, and say it on the
    line. Run again, it finds nothing free."""
    db, scope = ctx.db, TenantScope(ctx.tenant_id)
    part = db.get(models.ConfirmedSettlement, part_id)
    if part is None or part.tenant_id != ctx.tenant_id:
        return False
    # both accounts in the order of their ids, then everything is read again
    locked = passing.lock_accounts(
        db, ctx.tenant_id, {payer_id, part.billing_account_id}
    )
    stands = passing.stands_for(db, scope, part)
    amount = min(passing.unused_of(db, scope, part), stands)
    if amount <= 0 or locked[payer_id].closed_on is not None:
        return False
    line_ref = passing.line_of(part)
    _job_run(
        ctx,
        "billing.payment.give_part_back",
        passing.GivePartBack(
            billing_account_id=payer_id, part_id=part.id, occurred_at=ctx.now
        ),
        # what had gone before only grows, so each giving back has its own key
        f"give_part_back:{part.id}:{Decimal(part.amount) - stands}",
    )
    line = db.scalar(
        select(PaymentForOthersLine)
        .where(
            PaymentForOthersLine.tenant_id == ctx.tenant_id,
            PaymentForOthersLine.id == UUID(line_ref),
        )
        .with_for_update()
    )
    if line is None or line.state != PartState.PAID:
        return True
    line.amount_paid = sum(
        (
            passing.stands_for(db, scope, one)
            for one in passing.parts_of_line(db, scope, line_ref)
        ),
        Decimal(0),
    )
    if line.amount_paid > 0:
        line.why = "Part was given back"
    else:
        line.state, line.why = PartState.TAKEN_BACK, "Given back"
    db.flush()
    again = f":{part.id}:{Decimal(part.amount) - stands + amount}"
    _tell(ctx, line, GIVEN_BACK_NOTICE, {"amount": amount}, again=again)
    return True


def _give_back(sessions: Any, ctx: Any, tenant_id: UUID) -> tuple[int, int]:
    """Every part with money lying unused, each in its own save."""
    with sessions.transaction() as db:
        found = [
            (part.id, payer)
            for part, payer in passing.parts_to_give_back(db, tenant_id)
        ]
    given = failed = 0
    for part_id, payer_id in found:
        try:
            with sessions.transaction() as db:
                given += give_part_back(ctx(db), part_id, payer_id)
        except Exception:  # the nightly list names what stays
            _LOG.exception("money on a part was not given back")
            failed += 1
    return given, failed


def _finish(sessions: Any, ctx: Any, tenant_id: UUID) -> int:
    """A list with no line waiting is finished, by its own declared step."""
    head, line = PaymentForOthers, PaymentForOthersLine
    with sessions.transaction() as db:
        done = list(
            db.scalars(
                select(head.id).where(
                    head.tenant_id == tenant_id,
                    head.status == ListState.WAITING,
                    ~select(line.id)
                    .where(
                        line.tenant_id == tenant_id,
                        line.list_id == head.id,
                        line.state == PartState.WAITING,
                    )
                    .exists(),
                )
            )
        )
    failed = 0
    for list_id in done:
        try:
            with sessions.transaction() as db:
                carry_out(
                    ctx(db),
                    PaymentForOthers,
                    "finish",
                    list_id,
                    key=Key("job", f"finish:{list_id}"),
                )
        except Exception:
            _LOG.exception("a payment for others was not finished")
            failed += 1
    return failed


def pay_for_others_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Each line in its own save: one fault stays its own, and what stopped
    halfway goes on at the next run."""
    tenant_id, job = context.tenant_id, running_job()
    if tenant_id is None or job is None:
        raise RuntimeError("this run is started by the job runner only")
    line = PaymentForOthersLine
    with sessions.transaction() as db:
        ids = list(
            db.scalars(
                select(line.id)
                .where(line.tenant_id == tenant_id, line.state == PartState.WAITING)
                .order_by(line.created_at, line.id)
            )
        )
    counted = {"done": 0, "failed": 0}

    def ctx(db: Any) -> ListContext:
        return ListContext(
            db=db,
            tenant_id=tenant_id,
            actor=None,
            actor_id=job,
            now=datetime.now(UTC),
            audience=STAFF,
        )

    for line_id in ids:
        try:
            with sessions.transaction() as db:
                pay_line(ctx(db), line_id)
            counted["done"] += 1
        except Exception:
            _LOG.exception("a line of a payment for others was not paid")
            counted["failed"] += 1
            try:
                with sessions.transaction() as db:
                    give_up(ctx(db), line_id)
            except Exception:  # listed; the other lines go on
                _LOG.exception("a line of a payment for others was not let go")
    given, failed = _give_back(sessions, ctx, tenant_id)
    counted["given_back"] = given
    counted["failed"] += failed + _finish(sessions, ctx, tenant_id)
    return JobOutcome(counters=counted)


def _accounts_too(db: Any, tenant_id: UUID, list_id: UUID) -> dict[type, list[UUID]]:
    """Every account the list touches is locked before anything of its money,
    and its lines, which the actions write."""
    head, line = PaymentForOthers, PaymentForOthersLine
    payer = db.scalars(
        select(head.billing_account_id).where(
            head.tenant_id == tenant_id, head.id == list_id
        )
    )
    theirs = db.scalars(
        select(line.customer_account_id).where(
            line.tenant_id == tenant_id, line.list_id == list_id
        )
    )
    lines = db.scalars(
        select(line.id).where(line.tenant_id == tenant_id, line.list_id == list_id)
    )
    return {
        models.BillingAccount: sorted({*payer, *theirs}),
        PaymentForOthersLine: sorted(lines),
    }


_STEP: Final = Step(writes=(PaymentForOthersLine,), also=_accounts_too)
actions_of(
    PaymentForOthers,
    module=module,
    steps={
        "record": _STEP,
        "hold": _STEP,
        "take_back": _STEP,
        "finish": _STEP,
        "end": _STEP,
    },
)
carried_by(PaymentForOthers, "record", _record, inside=True, moves_value=True)
carried_by(PaymentForOthers, "hold", _hold_received, inside=True, moves_value=True)
carried_by(PaymentForOthers, "take_back", _take_back, moves_value=True)
carried_by(PaymentForOthers, "end", _end, inside=True, moves_value=True)

OTHERS_LINE = resource(
    PaymentForOthersLine, create=_new_line, change=_edit_line, refusals=WORDS
)
OTHERS = resource(
    PaymentForOthers,
    lines=(OTHERS_LINE,),
    create=_new,
    change=_edit,
    refusals=(*WORDS, *money_buttons._REFUSALS),
)

__all__ = [
    "OTHERS",
    "OTHERS_LINE",
    "OTHERS_TABLES",
    "ListState",
    "PartState",
    "PaymentForOthers",
    "PaymentForOthersLine",
    "lines_of",
    "money_taken_back",
    "part_problem",
]
