"""Customer money from the bank: a statement line given to a customer (D-445).

One line, one customer. Its parts add up to the line exactly; each is a payment
already recorded, which is matched, or money recorded now, which is unused money
on the customer's account: never a debt, and nothing is put on an invoice by
this. No part typed means the whole line is new money. Undoing gives both sides
back: the match and the note of the money go, and what was recorded here is
taken out of the account again.

Composed with billing's customer accounts (`with_accounts`). Banking is only
reached where it is composed; without it no line can be chosen.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_billing import (
    NO_SUCH_INVOICE,
    AcceptSettlementV2,
    BillingError,
    BillingPorts,
    GiveMoneyBack,
    NameBank,
    SettlementFundingLane,
    accounts_paid_from,
    accounts_to_lock,
    bank_namings_by,
    billing_commands,
    given_back,
    matching_account,
    payment_bank_of,
    payment_to_match,
    payment_used,
    put_on_invoice,
)
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, lock_together, run_command
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    Use,
    action,
    choice,
    currency,
    kept,
    kind,
    lets_go,
    link,
    none,
    read_declarations,
    reference,
    removed_only,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import quantity as exact
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import DomainError, ForbiddenError
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    FilterSpec,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.money import Money
from dotmac_kernel.money import currency as money_currency
from dotmac_kernel.record_actions import Step
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import Index, select
from sqlalchemy import text as sql
from sqlalchemy.orm import Mapped

from dotmac_money_flows._order_hold import hold_for_order
from dotmac_money_flows.bank import banking
from dotmac_money_flows.models import SCHEMA
from dotmac_money_flows.order_port import (
    TellOrderArgs,
    order_by_number,
    order_owed,
    queue_telling,
)

# an optional reference reads what it names as the declarations are made
read_declarations("banking")

READ: Final = "money_flows.bank_receipt.read"
CHANGE: Final = "money_flows.bank_receipt.change"
TABLES: Final = ("bank_receipts", "bank_receipt_parts")
MATCH: Final = "money_flows.bank_receipt.match"
UNDO: Final = "money_flows.bank_receipt.undo"

#: Money recorded here says so, so that the same money typed by hand is asked about.
_SOURCE: Final = "bank_line"
#: Payments whose money came in by a person's own note of it (on the account,
#: from a file, or as the deposit of an order): these a line may show. A
#: provider's money reaches the bank in its payout, not one by one.
_MATCHED_SOURCES: Final = frozenset({"by_hand", "import", "sales"})
_EVIDENCE: Final = "recorded_by_hand"
_REF: Final = "billing.payment:"


def _named_by(receipt_id: UUID) -> str:
    """What a payment's bank was named by: the receipt, to take it back."""
    return f"money_flows.bank_receipt:{receipt_id}"


def _word(key: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.bank_receipt.{key}", english)


NO_BANKING: Final = _word("no_banking", "Bank statements are not switched on")
CARD_LINE = "This line is of a company card."
NO_LINE: Final = _word("no_line", "Choose a statement line")
NOT_IN: Final = _word("not_in", "Only money that came in belongs to a customer")
MATCHED_ALREADY: Final = _word("matched", "This line is matched already")
PAYOUT: Final = _word(
    "payout",
    "A provider's payout of this amount is not matched yet: match that in banking",
)
OTHER_CURRENCY: Final = _word("currency", "The account is in another currency")
NOT_ADDING: Final = _word("adds", "The parts don't add up to the line")
AMOUNT: Final = _word("amount", "Give an amount above zero, in this currency")
NOT_THEIRS: Final = _word("theirs", "That payment is not this customer's")
OTHER_BANK: Final = _word(
    "other_bank",
    "That payment names another bank: correct it on the payment first",
)
NOT_BANK: Final = _word("source", "That payment did not come to the bank by itself")
OTHER_AMOUNT: Final = _word("other_amount", "A part is the whole of its payment")
TAKEN_BACK: Final = _word("taken_back", "That payment was taken back")
TIED: Final = _word("tied", "That payment is matched to the bank already")
TWICE: Final = _word("twice", "A payment stands twice")
USED: Final = _word("used", "The money is used on an invoice: take it off first")
BANK_PAID_BACK: Final = _word(
    "bank_paid_back",
    "Money of a payment on this line was given back from this bank, so the match "
    "stays. If the money is in another bank, move it with an entry in the books.",
)
NOT_POSSIBLE: Final = _word("not_possible", "This is not possible now")
FIXED: Final = _word("fixed", "Only a draft is changed")
SEEMS_IN: Final = _word(
    "paid_twice", "This money seems to be in already. Say why it is another payment."
)
NO_ORDER: Final = _word(
    "order", "No order of this account waits for money under that number"
)
OVER_ORDER: Final = _word(
    "order_over", "More than the order still lacks: put the rest on another part"
)
RECORDED_ORDER: Final = _word(
    "order_recorded", "A payment already recorded is matched without an order"
)
WORDS: Final = (
    NO_BANKING,
    NO_LINE,
    NOT_IN,
    MATCHED_ALREADY,
    PAYOUT,
    OTHER_CURRENCY,
    NOT_ADDING,
    AMOUNT,
    NOT_THEIRS,
    NOT_BANK,
    OTHER_BANK,
    OTHER_AMOUNT,
    TAKEN_BACK,
    TIED,
    TWICE,
    USED,
    BANK_PAID_BACK,
    NOT_POSSIBLE,
    FIXED,
    SEEMS_IN,
    NO_ORDER,
    OVER_ORDER,
    RECORDED_ORDER,
)


class ReceiptStatus(str, enum.Enum):
    DRAFT = "draft"
    MATCHED = "matched"
    UNDONE = "undone"


_ENTRY = Use.LIST | Use.PAGE | Use.FORM


class BankReceipt(Record):
    __tablename__ = "bank_receipts"
    __kind__ = kind(
        "bank_receipt",
        "Bank line given to a customer",
        plural="Customer money from the bank",
        no_own_fields="money on its way",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "match",
                    "Match",
                    right=CHANGE,
                    from_states=("draft",),
                    to="matched",
                    ask={
                        "another_payment": text(
                            "Why it is another payment (only if asked)", 200
                        ),
                        "invoice_number": text("For invoice (number)", 80),
                    },
                    optional=("another_payment", "invoice_number"),
                    works_out=lambda *given: _works(*given),
                    undone_by="undo",
                ),
                lets_go(
                    action(
                        "undo",
                        "Undo",
                        right=CHANGE,
                        from_states=("matched",),
                        to="undone",
                        reason=True,
                        undone_by=(
                            "can't be undone, because an undone receipt stays; "
                            "the line is matched again by a new one"
                        ),
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="currency_code",
        no_import="A line is given to a customer by a person.",
        ends=kept(
            "A matching is undone, with the payment it recorded; the receipt stays."
        ),
    )
    # one line is one customer's: a second receipt is matched only after undo
    __table_args__ = (
        Index(
            "uq_bank_receipts_line",
            "tenant_id",
            "statement_line_id",
            unique=True,
            postgresql_where=sql("status = 'matched'"),
        ),
        {"schema": SCHEMA},
    )

    #: Empty never: a reference into a module that may be absent is optional to
    #: the definition, and `_new` asks for it.
    statement_line_id: Mapped[UUID | None] = reference(
        "Bank line",
        why="banking is optional",
        of="banking.bank_statement_line",
        kept="line_name",
        uses=_ENTRY | Use.FILTER,
    )
    line_name: Mapped[str | None] = text("Bank line name", 200, uses=Use.FILE)
    #: As the line: never empty, asked by `_new`.
    billing_account_id: Mapped[UUID | None] = reference(
        "Customer account",
        why="billing keeps the account",
        of="billing.billing_account",
        uses=_ENTRY | Use.FILTER,
    )
    currency_code: Mapped[str | None] = currency("Currency", uses=Use.LIST | Use.PAGE)
    status: Mapped[ReceiptStatus] = choice(
        "Status",
        ReceiptStatus,
        default=ReceiptStatus.DRAFT,
        uses=Use.LIST | Use.PAGE | Use.FILTER,
    )
    #: Banking's match of the line, to undo it by.
    decision_id: Mapped[UUID | None] = reference(
        "Match", why="banking's decision", uses=Use.FILE
    )


class BankReceiptPart(Record):
    __tablename__ = "bank_receipt_parts"
    __kind__ = kind(
        "bank_receipt_part",
        "Part of a bank line",
        read=READ,
        change=CHANGE,
        lifecycle=none("its receipt's"),
        sees=THROUGH_PARENT,
        parent="receipt_id",
        numbered=True,
        line="line_number",
        ends=removed_only("while its receipt is a draft; matched, it stays"),
        title="note",
        no_export="shown with its receipt",
        no_import="typed",
        no_own_fields="money on its way",
    )
    __table_args__ = ({"schema": SCHEMA},)

    receipt_id: Mapped[UUID] = link("bank_receipt", "Receipt", uses=_ENTRY)
    line_number: Mapped[int] = whole("Part", uses=Use.LIST | Use.PAGE)
    settlement_id: Mapped[UUID | None] = reference(
        "Payment already recorded (empty: record it now)",
        why="billing keeps the payment",
        of="billing.billing_payment",
        uses=_ENTRY,
    )
    amount: Mapped[Decimal] = exact("Amount", uses=_ENTRY)
    #: The order this money is for: recorded now and set aside for it.
    order_number: Mapped[str | None] = text(
        "Order it pays (empty: none)", 50, uses=_ENTRY
    )
    note: Mapped[str | None] = text("Note", 200, uses=_ENTRY)
    #: Set by the match: the note of the money in banking's cash account.
    observation_id: Mapped[UUID | None] = reference(
        "Note of the money", why="banking's record", uses=Use.FILE
    )
    #: This match recorded the payment, so undoing it takes it back.
    made_here: Mapped[UUID | None] = reference(
        "Recorded here", why="the payment this match made", uses=Use.FILE
    )


# how a person divides one bank line, checked against the line at the press
BankReceiptPart.__table__.c.amount.info["amount"] = "asked"


def _banking() -> Any:
    """Banking, as the link answers it; refused where banking is left out or off."""
    found = banking()
    if found is None:
        raise ActionRefused(NO_BANKING)
    return found


def _line(ctx: ListContext, line_id: UUID) -> Any:
    line = _banking().line(ctx, line_id)
    # none: no such line, or a private one this person may not see; who may not
    # see it learns nothing of it, not even its words
    if line is None:
        raise ActionRefused(NO_LINE)
    if not line.our_money:
        # money back on a company card is not a customer's payment
        raise ActionRefused(CARD_LINE)
    if not line.credit:
        raise ActionRefused(NOT_IN)
    if line.matched:
        raise ActionRefused(MATCHED_ALREADY)
    # a payout noted and not yet matched: the line is the provider's
    if line.awaited:
        raise ActionRefused(PAYOUT)
    return line


def _account(ctx: ListContext, account_id: UUID) -> Any:
    found = matching_account(
        ctx.db, scope=TenantScope(ctx.tenant_id), account_id=account_id
    )
    if found is None:
        raise ActionRefused(NOT_THEIRS)
    return found


def _parts(ctx: ListContext, receipt_id: UUID) -> list[Any]:
    return list(
        ctx.db.scalars(
            select(BankReceiptPart)
            .where(
                BankReceiptPart.tenant_id == ctx.tenant_id,
                BankReceiptPart.receipt_id == receipt_id,
            )
            .order_by(BankReceiptPart.line_number)
        )
    )


def _exact_amount(value: Decimal, account: Any) -> Decimal:
    exponent = Decimal(1).scaleb(-account.minor_units)
    if value <= 0 or value != value.quantize(exponent):
        raise ActionRefused(AMOUNT)
    return value


def _recorded(ctx: ListContext, account: Any, line: Any, part: Any) -> None:
    """A payment already recorded that this part may be matched to."""
    payment = payment_to_match(
        ctx.db, scope=TenantScope(ctx.tenant_id), settlement_id=part.settlement_id
    )
    if payment is None or payment.billing_account_id != account.id:
        raise ActionRefused(NOT_THEIRS)
    if payment.source_system not in _MATCHED_SOURCES:
        raise ActionRefused(NOT_BANK)
    if payment.currency != account.currency or payment.amount != part.amount:
        raise ActionRefused(OTHER_AMOUNT)
    if payment_bank_of(ctx.db, ctx.tenant_id, payment.id) not in (
        "",
        line.account_code,
    ):
        raise ActionRefused(OTHER_BANK)
    if payment.refunded:
        raise ActionRefused(TAKEN_BACK)
    if _banking().noted(ctx.db, ctx.tenant_id, f"{_REF}{payment.id}"):
        raise ActionRefused(TIED)


@dataclass(frozen=True)
class _Ready:
    receipt: Any
    line: Any
    account: Any
    #: (payment already recorded or none, amount) in order.
    parts: tuple[tuple[Any, Decimal], ...]
    rows: tuple[Any, ...]
    #: The order each of ``rows`` pays, by its number on the part.
    orders: Mapping[UUID, UUID]


def _waiting(ctx: ListContext, account: Any, number: str) -> Any:
    """(order id, what it lacks) of the order of this account waiting under
    ``number``; None: there is none."""
    order_id = order_by_number(ctx.db, ctx.tenant_id, number)
    owed = None if order_id is None else order_owed(ctx.db, ctx.tenant_id, order_id)
    if (
        owed is None
        or not owed.waiting
        or owed.billing_account_id != account.id
        or owed.owing.currency.code != account.currency
    ):
        return None
    return order_id, owed.owing.amount


def _orders_of(ctx: ListContext, account: Any, rows: Any) -> dict[UUID, UUID]:
    """By part: the order it pays; together never more than the order lacks."""
    found: dict[UUID, UUID] = {}
    lacks: dict[UUID, Decimal] = {}
    for row in rows:
        number = (row.order_number or "").strip()
        if not number:
            continue
        if row.settlement_id:
            raise ActionRefused(RECORDED_ORDER)
        waiting = _waiting(ctx, account, number)
        if waiting is None:
            raise ActionRefused(NO_ORDER)
        order_id, owing = waiting
        left = lacks.get(order_id, owing) - row.amount
        if left < 0:
            raise ActionRefused(OVER_ORDER)
        lacks[order_id], found[row.id] = left, order_id
    return found


def _named_in_reference(ctx: ListContext, account: Any, line: Any) -> list[str]:
    """Order numbers of this account that the line's own reference carries: a
    suggestion for the person, nothing is booked by it."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9/-]*", str(line.reference or ""))
    return [word for word in words if _waiting(ctx, account, word) is not None]


def _ready(ctx: ListContext, receipt_id: UUID) -> _Ready:
    receipt = ctx.db.get(BankReceipt, receipt_id)
    line = _line(ctx, receipt.statement_line_id)
    account = _account(ctx, receipt.billing_account_id)
    if account.currency != line.currency_code:
        raise ActionRefused(OTHER_CURRENCY)
    rows = tuple(_parts(ctx, receipt_id))
    if not rows:
        return _Ready(receipt, line, account, ((None, line.amount),), rows, {})
    chosen = [row.settlement_id for row in rows if row.settlement_id]
    if len(chosen) != len(set(chosen)):
        raise ActionRefused(TWICE)
    for row in rows:
        _exact_amount(row.amount, account)
        if row.settlement_id:
            _recorded(ctx, account, line, row)
    if sum((row.amount for row in rows), Decimal(0)) != line.amount:
        raise ActionRefused(NOT_ADDING)
    parts = tuple((row.settlement_id, row.amount) for row in rows)
    orders = _orders_of(ctx, account, rows)
    return _Ready(receipt, line, account, parts, rows, orders)


def _works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    ready = _ready(ctx, UUID(record_id))
    code, places = ready.account.currency, ready.account.minor_units
    exponent = Decimal(1).scaleb(-places)
    paying = [row.order_number for row in ready.rows] or [None]
    said = tuple(
        (
            "Matched to the payment recorded"
            if payment
            else f"Recorded now and set aside for order {number.strip()}"
            if number and number.strip()
            else "Recorded now as unused money",
            f"{amount.quantize(exponent):,}",
        )
        for (payment, amount), number in zip(ready.parts, paying, strict=True)
    )
    if not ready.orders:
        said += tuple(
            (f"The line names order {number}: type it on a part to pay it", "")
            for number in _named_in_reference(ctx, ready.account, ready.line)
        )
    return Worked(
        columns=("", code),
        rows=said,
        totals=((f"Bank line {code}", ready.line.amount),),
    )


def _billing(ctx: ListContext, name: str, value: Any, key: Key) -> Any:
    ports = BillingPorts(confirmation_evidence=frozenset({_EVIDENCE}))
    try:
        return run_command(ctx, billing_commands(ports)[name], value, key)
    except ForbiddenError:
        raise ActionForbidden(name.replace(".", "_")) from None
    except (BillingError, DomainError) as refusal:
        if getattr(refusal, "code", "") == "billing.paid_twice":
            raise ActionRefused(SEEMS_IN) from None
        # billing's own refusal: its pages say it in full
        raise ActionRefused(NOT_POSSIBLE) from None


def _named_first(
    ctx: ListContext,
    account_id: UUID,
    number: str,
    fresh: list[tuple[UUID, Money]],
    paid_at: datetime,
) -> None:
    """The invoice named for the line takes the money recorded now first; what
    it doesn't take stays unused. A number that fits nothing refuses the match."""
    command = billing_commands(BillingPorts())["billing.payment.spread"]
    put_any = False
    for payment_id, amount in fresh:
        try:
            put = put_on_invoice(
                ctx,
                command,
                account_id=account_id,
                number=number,
                amount=amount,
                paid_at=paid_at,
                source_ref=f"billing.named:{payment_id}",
            )
        except ForbiddenError:
            raise ActionForbidden("billing_payment_spread") from None
        except (BillingError, DomainError):
            raise ActionRefused(NOT_POSSIBLE) from None
        if put is None:
            break  # nothing left to pay on it
        put_any = True
    if not put_any:
        raise SaidRefusal(f"{NO_SUCH_INVOICE}.")


def match(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    """Runs as the receipt's "match": every command in the one save."""
    bank = _banking()
    confirm_worked("match", str(record_id))
    ready = _ready(ctx, record_id)
    line, account = ready.line, ready.account
    rows = list(ready.rows)
    # every row of billing (300) and banking (600) before the first command: a
    # later command in the same save only touches rows already held
    calls = bank.locks_to_match(line.account_id, line.id)
    if not rows or any(row.settlement_id is None for row in rows):
        receive = billing_commands(BillingPorts())["billing.payment.receive"]
        money_of = SimpleNamespace(billing_account_id=account.id)
        calls.append((receive, money_of, Key("form", "locks")))
    # a payment recorded without a bank is named by this line
    unnamed = {
        row.settlement_id
        for row in rows
        if row.settlement_id
        and not payment_bank_of(ctx.db, ctx.tenant_id, row.settlement_id)
    }
    if unnamed:
        name = billing_commands(BillingPorts())["billing.payment.name_bank"]
        money_of = SimpleNamespace(billing_account_id=account.id)
        calls.append((name, money_of, Key("form", "locks")))
    lock_together(ctx, calls)
    if not rows:
        row = BankReceiptPart(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            receipt_id=record_id,
            line_number=1,
            amount=line.amount,
        )
        ctx.db.add(row)
        ctx.db.flush()
        rows = [row]
    paid_at = min(datetime.combine(line.transaction_date, time(12), UTC), ctx.now)
    money = money_currency(account.currency)
    allocations: list[tuple[UUID, Money]] = []
    #: Payments recorded by this press.
    fresh: list[tuple[UUID, Money]] = []
    for row in rows:
        amount = Money.of(row.amount, money)
        payment_id = row.settlement_id
        if payment_id is None:
            done = _billing(
                ctx,
                "billing.payment.receive",
                AcceptSettlementV2(
                    scope=TenantScope(ctx.tenant_id),
                    billing_account_id=account.id,
                    source_system=_SOURCE,
                    source_settlement_key=str(row.id),
                    source_version="1",
                    amount=amount,
                    occurred_at=paid_at,
                    observed_at=ctx.now,
                    confirmation_evidence=_EVIDENCE,
                    funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
                    another_payment=str(values.get("another_payment") or "").strip(),
                    cash_destination_ref=line.account_code,
                ),
                Key("form", f"{key.value}:{row.id}:paid"),
            )
            payment_id = row.settlement_id = row.made_here = done.record_id
            fresh.append((payment_id, amount))
        elif payment_id in unnamed:
            _billing(
                ctx,
                "billing.payment.name_bank",
                NameBank(
                    billing_account_id=account.id,
                    settlement_id=payment_id,
                    bank_ref=line.account_code,
                    reason="Matched to a bank line",
                    actor_ref=str(ctx.actor_id),
                    source_ref=_named_by(record_id),
                ),
                Key("form", f"{key.value}:{row.id}:bank"),
            )
        ref = f"{_REF}{payment_id}"
        noted = bank.note_money_in(
            ctx,
            account_id=line.account_id,
            on=line.transaction_date,
            amount=amount,
            source_ref=ref,
            # undone and matched again is a new note of the same money
            source_version=str(record_id),
            description="Customer payment",
            reference=line.reference,
            key=Key("form", f"{key.value}:{row.id}:noted"),
        )
        row.observation_id = noted
        allocations.append((noted, amount))
        if (order_id := ready.orders.get(row.id)) is not None:
            _for_order(ctx, account.id, order_id, payment_id, amount, key, row.id)
    ctx.db.flush()
    if number := str(values.get("invoice_number") or "").strip():
        _named_first(ctx, account.id, number, fresh, paid_at)
    ready.receipt.decision_id = bank.accept(
        ctx, line.id, allocations, key=Key("form", f"{key.value}:matched")
    )
    ready.receipt.currency_code = account.currency
    ready.receipt.status = ReceiptStatus.MATCHED
    ctx.db.flush()


def _for_order(
    ctx: ListContext,
    account_id: UUID,
    order_id: UUID,
    settlement_id: UUID,
    amount: Money,
    key: Key,
    part_id: UUID,
) -> None:
    """Set aside for the order and told to it, as a payment by its link."""
    try:
        hold_for_order(
            ctx.db,
            TenantScope(ctx.tenant_id),
            account_id,
            settlement_id,
            amount,
            order_id,
            key=f"{key.value}:{part_id}:hold",
            at=ctx.now,
        )
    except ForbiddenError:
        raise ActionForbidden("billing_earmark_hold") from None
    queue_telling(
        ctx.db,
        ctx.tenant_id,
        TellOrderArgs(
            what="paid",
            order_id=order_id,
            settlement_id=settlement_id,
            amount=str(amount.amount),
            currency_code=amount.currency.code,
        ),
    )


def undo(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: Any,
    values: Mapping[str, Any],
) -> None:
    """Both sides back: the match, the notes, and the payments made here. Refused
    whole where money recorded here has been used since."""
    bank = _banking()
    receipt = ctx.db.get(BankReceipt, record_id)
    rows = _parts(ctx, record_id)
    scope = TenantScope(ctx.tenant_id)
    made = []
    for row in rows:
        if row.made_here is None:
            continue
        payment = payment_to_match(ctx.db, scope=scope, settlement_id=row.made_here)
        used = payment_used(ctx.db, scope=scope, settlement_id=payment.id)
        if used:
            raise ActionRefused(USED)
        made.append(payment)
    why = reason.strip()
    notes = [row.observation_id for row in rows]
    calls = bank.locks_to_unmatch(receipt.decision_id, notes)
    bounce = billing_commands(BillingPorts())["billing.payment.bounce"]
    calls += [
        (bounce, SimpleNamespace(settlement_id=payment.id), Key("form", "locks"))
        for payment in made
    ]
    namings = bank_namings_by(ctx.db, ctx.tenant_id, _named_by(record_id))
    if any(given_back(ctx.db, ctx.tenant_id, n.settlement_id) for n in namings):
        raise ActionRefused(BANK_PAID_BACK)
    name = billing_commands(BillingPorts())["billing.payment.name_bank"]
    calls += [(name, named, Key("form", "locks")) for named in namings]
    lock_together(ctx, calls)
    bank.undo_match(
        ctx, receipt.decision_id, reason=why, key=Key("form", f"{key.value}:unmatched")
    )
    for row in rows:
        bank.withdraw(
            ctx,
            row.observation_id,
            reason=why,
            key=Key("form", f"{key.value}:{row.id}:withdrawn"),
        )
    # after the notes are gone: the books go back to where they stood
    for named in namings:
        _billing(
            ctx,
            "billing.payment.name_bank",
            NameBank(
                billing_account_id=named.billing_account_id,
                settlement_id=named.settlement_id,
                bank_ref=named.from_ref,
                reason=why,
                actor_ref=str(ctx.actor_id),
            ),
            Key("form", f"{key.value}:{named.settlement_id}:bank_back"),
        )
    for payment in made:
        _billing(
            ctx,
            "billing.payment.bounce",
            GiveMoneyBack(
                settlement_id=payment.id,
                amount=Money.of(payment.amount, money_currency(payment.currency)),
                occurred_at=ctx.now,
                source_ref=f"bank_receipt:{record_id}:{payment.id}",
                reason=why,
                actor_ref=str(ctx.actor_id),
                never_came_in=True,
            ),
            Key("form", f"{key.value}:{payment.id}:back"),
        )
    receipt.status = ReceiptStatus.UNDONE
    ctx.db.flush()


def also_locks(db: Any, tenant_id: UUID, receipt_id: UUID) -> dict[type, list[UUID]]:
    """The customer's account is locked before anything of its money, and with
    it, in the order of their ids, every account a payment made here has paid for:
    undoing the receipt takes those parts back."""
    own = db.scalars(
        select(BankReceipt.billing_account_id).where(
            BankReceipt.tenant_id == tenant_id, BankReceipt.id == receipt_id
        )
    )
    made = db.scalars(
        select(BankReceiptPart.made_here).where(
            BankReceiptPart.tenant_id == tenant_id,
            BankReceiptPart.receipt_id == receipt_id,
            BankReceiptPart.made_here.is_not(None),
        )
    ).all()
    paid_for = accounts_paid_from(
        db, scope=TenantScope(tenant_id), settlement_ids=tuple(made)
    )
    return accounts_to_lock((*own, *paid_for))


def match_locks(db: Any, tenant_id: UUID, receipt_id: UUID) -> dict[type, list[UUID]]:
    """Its parts too: the match writes on each (one it makes itself is its own)."""
    parts = db.scalars(
        select(BankReceiptPart.id).where(
            BankReceiptPart.tenant_id == tenant_id,
            BankReceiptPart.receipt_id == receipt_id,
        )
    ).all()
    return {**also_locks(db, tenant_id, receipt_id), BankReceiptPart: list(parts)}


STEPS: Final = {
    "match": Step(writes=(BankReceiptPart,), also=match_locks),
    "undo": Step(also=also_locks),
}


def _draft_of(ctx: ListContext, receipt_id: UUID) -> Any:
    receipt = ctx.db.get(BankReceipt, receipt_id)
    if receipt is None or receipt.status != ReceiptStatus.DRAFT:
        raise ActionRefused(FIXED)
    return receipt


def _checked(ctx: ListContext, line_id: Any, account_id: Any) -> tuple[str, str]:
    """The line's name as receipts keep it, and the currency."""
    if not line_id:
        raise FieldErrors({"statement_line_id": NO_LINE})
    line = _line(ctx, line_id)
    if not account_id:
        raise FieldErrors({"billing_account_id": NOT_THEIRS})
    account = _account(ctx, account_id)
    if account.currency != line.currency_code:
        raise FieldErrors({"billing_account_id": OTHER_CURRENCY})
    # a private line's words are not copied where every reader of receipts sees
    private = line.private
    return "Private line" if private else line.description[:200], account.currency


def _new(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    name, code = _checked(
        ctx, values.get("statement_line_id"), values.get("billing_account_id")
    )
    ctx.db.add(
        BankReceipt(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=ReceiptStatus.DRAFT,
            currency_code=code,
            line_name=name,
            **values,
        )
    )


def _edit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _draft_of(ctx, record_id)
    name, code = _checked(
        ctx,
        values.get("statement_line_id", row.statement_line_id),
        values.get("billing_account_id", row.billing_account_id),
    )
    for field, value in values.items():
        setattr(row, field, value)
    row.line_name, row.currency_code = name, code


def _new_part(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _draft_of(ctx, values["receipt_id"])
    ctx.db.add(BankReceiptPart(id=record_id, tenant_id=ctx.tenant_id, **values))


def _edit_part(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(BankReceiptPart, record_id)
    _draft_of(ctx, row.receipt_id)
    for name, value in values.items():
        setattr(row, name, value)


def line_is_open(ctx: ListContext, list_code: str, line_id: str) -> bool:
    """Where the button stands on a statement line: money in, not matched."""
    try:
        _line(ctx, UUID(str(line_id)))
    except ActionRefused:
        return False
    return True


RECEIPTS = resource(
    BankReceipt,
    create=_new,
    change=_edit,
    refusals=WORDS,
    # the button on a statement line opens the form with that line
    filter_words=(
        FilterSpec(
            "statement_line_id",
            _word("filter.line", "Bank line"),
            common=False,
            record="bank_statement_line",
        ),
    ),
)
RECEIPT_PARTS = resource(
    BankReceiptPart, create=_new_part, change=_edit_part, refusals=WORDS
)

__all__ = [
    "CHANGE",
    "MATCH",
    "READ",
    "RECEIPTS",
    "RECEIPT_PARTS",
    "STEPS",
    "TABLES",
    "UNDO",
    "WORDS",
    "BankReceipt",
    "BankReceiptPart",
    "ReceiptStatus",
    "line_is_open",
    "match",
    "undo",
]
