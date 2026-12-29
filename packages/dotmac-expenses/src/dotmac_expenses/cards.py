"""Company cards: who holds one, its statement lines, and what becomes of each.

Every line is booked on its own day between the card account and the waiting
account "Card spending to explain". A claim paid by company card, private
spending, a refund or a repayment takes it from the waiting account. So the
card account agrees with the statement, and what is owed to staff never holds
card money.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
from typing import Any
from uuid import UUID, uuid4

from dotmac_approvals import KernelPeople, People, get_definition
from dotmac_kernel.booking import (
    Entry,
    Line,
    MonthRefused,
    clearing_refusal,
    declare_unrevalued_accounts,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.employment import employment_road
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import currency
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_expenses import advance_approval, approval, card_feed, money, steps
from dotmac_expenses.booking_claims import (
    OWNER,
    account_of,
    ledger_if_any,
    put_back_tax_line,
    take_back_tax_line,
    take_back_tax_part,
    the_ledger,
)
from dotmac_expenses.card_settings import (
    CARD_CATEGORIES,
    CARD_RATE_ACCOUNT,
    CARD_WAITING_ACCOUNT,
    SAME_AMOUNT,
    SAME_AMOUNT_DAYS,
)
from dotmac_expenses.contracts import (
    ClaimLineDraft,
    ClaimStatus,
    Conflict,
    CreateClaim,
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
)
from dotmac_expenses.models import (
    AdvanceKind,
    AdvanceStatus,
    AdvanceUse,
    CardHolding,
    CardKind,
    CardLine,
    CardLineDirection,
    CardLineState,
    CardRefund,
    CardStatus,
    CashAdvance,
    ClaimLiability,
    ClaimLiabilityLine,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    PaidBy,
)

MANAGE_RIGHT = "expenses.cards.manage"
STATEMENT_RIGHT = "expenses.cards.statement"
HOLDER_RIGHT = "expenses.claims.submit"

OUT = CardLineDirection.OUT.value
IN = CardLineDirection.IN.value
#: A claim in one of these no longer holds its card lines.
_LET_GO = (
    ClaimStatus.CANCELLED,
    ClaimStatus.REJECTED,
    ClaimStatus.APPROVAL_WITHDRAWN,
)
#: A private debt in one of these stands or is being decided.
_STANDING = (
    AdvanceStatus.DRAFT,
    AdvanceStatus.SUBMITTED,
    AdvanceStatus.APPROVED,
    AdvanceStatus.PAID_OUT,
    AdvanceStatus.SETTLED,
)
_LONG_NUMBER = re.compile(r"(?:\d[ \-]?){12,}\d")

NUMBER_REFUSED = (
    "Only the last four digits of a card are kept; take the longer number out."
)


def masked(text: str) -> str:
    """A bank's own words can't be changed: a long number keeps its last four."""
    return _LONG_NUMBER.sub(
        lambda found: "****" + re.sub(r"\D", "", found.group())[-4:], text
    )


def no_card_number(*said: str) -> None:
    """A full card number is never kept, in any field."""
    if any(_LONG_NUMBER.search(text or "") for text in said):
        raise InvalidCommand(NUMBER_REFUSED)


def _typed(said: str) -> str:
    """Words somebody types on a card line: a reason, never a card number."""
    no_card_number(said)
    return money._reason(said)


# --- reading -----------------------------------------------------------------


def _card(db: Session, tenant_id: UUID, card_id: UUID) -> CompanyCard:
    row = db.scalar(
        select(CompanyCard)
        .where(CompanyCard.tenant_id == tenant_id, CompanyCard.id == card_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFound("card not found")
    return row


def _line(db: Session, tenant_id: UUID, line_id: UUID) -> CardLine:
    card_id = db.scalar(
        select(CardLine.card_id).where(
            CardLine.tenant_id == tenant_id, CardLine.id == line_id
        )
    )
    if card_id is None:
        raise NotFound("card line not found")
    _card(db, tenant_id, card_id)  # the card first, then its line: one order
    row = db.scalar(
        select(CardLine)
        .where(CardLine.tenant_id == tenant_id, CardLine.id == line_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


def holder_on(db: Session, tenant_id: UUID, card_id: UUID, day: date) -> UUID | None:
    return db.scalar(
        select(CardHolding.person_party_id)
        .where(
            CardHolding.tenant_id == tenant_id,
            CardHolding.card_id == card_id,
            CardHolding.from_day <= day,
            func.coalesce(CardHolding.to_day, day) >= day,
        )
        .order_by(CardHolding.from_day.desc())
        .limit(1)
    )


def _private(db: Session, line: CardLine) -> CashAdvance | None:
    if line.advance_id is None:
        return None
    row = db.get(CashAdvance, line.advance_id)
    if row is None or row.status not in _STANDING:
        return None
    return row


def _claim_lines(
    db: Session,
    line: CardLine,
    *,
    without_claim: UUID | None = None,
    without_line: UUID | None = None,
) -> list[tuple[ExpenseClaimLine, ExpenseClaim]]:
    """The claim lines that hold this card line: of claims not let go."""
    found = db.execute(
        select(ExpenseClaimLine, ExpenseClaim)
        .join(ExpenseClaim, ExpenseClaim.id == ExpenseClaimLine.claim_id)
        .where(
            ExpenseClaim.tenant_id == line.tenant_id,
            ExpenseClaimLine.card_line_id == line.id,
            ExpenseClaim.status.not_in(_LET_GO),
        )
        .order_by(ExpenseClaimLine.created_at, ExpenseClaimLine.id)
    )
    return [
        (item, claim)
        for item, claim in found
        if claim.id != without_claim and item.id != without_line
    ]


def _claimed(db: Session, line: CardLine, **without: UUID) -> Decimal:
    return sum(
        (item.claimed_amount for item, _ in _claim_lines(db, line, **without)),
        Decimal(0),
    )


def unexplained(db: Session, line: CardLine, **without: UUID) -> Decimal:
    """What of a line nobody has said anything about, in the company's money."""
    if line.status in (
        CardLineState.MATCHED,
        CardLineState.DOUBLE,
        CardLineState.REMOVED,
    ):
        return Decimal(0)
    private = _private(db, line)
    said = _claimed(db, line, **without)
    # given back before anybody claimed it
    said += sum(
        (_share_of(x, line) for x in _refunds_of(db, line) if x.claim_line_id is None),
        Decimal(0),
    )
    if private is not None:
        said += private.approved_amount or private.amount
    return line.booked_amount - said


def _state_of(db: Session, line: CardLine, **without: UUID) -> str:
    """A line with a rest is to explain, also beside a claim."""
    if unexplained(db, line, **without) > 0:
        return CardLineState.TO_EXPLAIN.value
    if _claim_lines(db, line, **without):
        return CardLineState.IN_CLAIM.value
    return CardLineState.PRIVATE.value


def still_open() -> Any:
    """Lines not taken off the waiting account: not by an approved claim, a
    standing debt or a match."""
    pending_claim = exists().where(
        ExpenseClaimLine.tenant_id == CardLine.tenant_id,
        ExpenseClaimLine.card_line_id == CardLine.id,
        ExpenseClaim.id == ExpenseClaimLine.claim_id,
        ExpenseClaim.status.in_((ClaimStatus.DRAFT, ClaimStatus.SUBMITTED)),
    )
    pending_debt = exists().where(
        CashAdvance.tenant_id == CardLine.tenant_id,
        CashAdvance.id == CardLine.advance_id,
        CashAdvance.status.in_(
            (AdvanceStatus.DRAFT, AdvanceStatus.SUBMITTED, AdvanceStatus.APPROVED)
        ),
    )
    return or_(
        CardLine.status.in_(("to_explain", "disputed")),
        and_(
            CardLine.status.in_(("in_claim", "private")),
            or_(pending_claim, pending_debt),
        ),
    )


def _to(line: CardLine, status: str, own: str = "explain") -> list[steps.Step]:
    """The line's new status, as a step: it is written by a command only."""
    if line.status == status:
        return []
    return [steps.Step(line, status, "card_line", HOLDER_RIGHT, own=(CardLine, own))]


def _run(
    db: Session,
    tenant_id: UUID,
    moves: list[steps.Step],
    then: Callable[[], None] | None = None,
) -> None:
    if moves:
        steps.run(db, tenant_id, moves, then=then)
    db.flush()


def _theirs_or_manager(ctx: ListContext, line: CardLine) -> UUID:
    actor = money._person(ctx)
    if actor != line.holder_party_id:
        money._allowed(ctx, MANAGE_RIGHT)
    return actor


def _open_out(db: Session, line: CardLine) -> Decimal:
    if line.direction != OUT:
        raise InvalidLifecycle("only money that went out is explained")
    if line.status != CardLineState.TO_EXPLAIN:
        raise InvalidLifecycle("this line is not waiting to be explained")
    if line.holder_party_id is None:
        raise InvalidLifecycle(
            "nobody held the card that day: give it a holder from that day first"
        )
    left = unexplained(db, line)
    if left <= 0:
        raise InvalidLifecycle("nothing of this line is left to explain")
    return left


# --- leaving -----------------------------------------------------------------


def left_before(db: Session, tenant_id: UUID, day: date) -> set[UUID] | None:
    """Who had their last working day before ``day``; None where nobody says."""
    road = employment_road()
    if road is None or road.left is None:
        return None
    return set(db.scalars(road.left(db, tenant_id, day)))


def _last_day(
    db: Session, tenant_id: UUID, person: UUID, since: date, today: date
) -> date:
    """The leaver's last working day, not before ``since``. The road says only
    who left before a day, so the day is searched for."""

    def gone(day: date) -> bool:
        return person in (left_before(db, tenant_id, day) or ())

    if gone(date(1900, 1, 2)):  # ended with no day said: the day before today
        return max(since, today - timedelta(days=1))
    if gone(since):
        return since
    here, away = since, today
    while (away - here).days > 1:
        middle = here + (away - here) / 2
        if gone(middle):
            away = middle
        else:
            here = middle
    return here


def _free_lines(db: Session, held: CardHolding) -> None:
    """Lines after a holding's last day that nobody has said anything about are
    no longer that person's."""
    for line in db.scalars(
        select(CardLine).where(
            CardLine.tenant_id == held.tenant_id,
            CardLine.card_id == held.card_id,
            CardLine.holder_party_id == held.person_party_id,
            CardLine.day > held.to_day,
            CardLine.status == CardLineState.TO_EXPLAIN,
            CardLine.claim_line_id.is_(None),
            CardLine.advance_id.is_(None),
        )
    ):
        line.holder_party_id = None


def end_leavers(db: Session, tenant_id: UUID, today: date) -> int:
    """A holding ends on its holder's last working day. Their lines keep their
    name, to be settled; the card waits for the card manager."""
    gone = left_before(db, tenant_id, today)
    if not gone:
        return 0
    ended = 0
    for held in db.scalars(
        select(CardHolding)
        .where(
            CardHolding.tenant_id == tenant_id,
            func.coalesce(CardHolding.to_day, today) >= today,
        )
        .with_for_update()
    ):
        if held.person_party_id not in gone:
            continue
        held.to_day = _last_day(
            db, tenant_id, held.person_party_id, held.from_day, today
        )
        _free_lines(db, held)
        ended += 1
    db.flush()
    return ended


# --- the card ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NewCard:
    name: str
    card_kind: str
    issuer: str
    last_four: str
    currency_code: str
    starts_on: date
    expiry_month: str = ""
    line_limit: Decimal | None = None
    monthly_limit: Decimal | None = None
    account_id: UUID | None = None
    bank_account_id: UUID | None = None


def _bank_ledger_account(
    db: Session, tenant_id: UUID, bank_account_id: UUID, card_kind: str, code: str
) -> UUID | None:
    feed = card_feed.giver()
    if feed is None:
        raise InvalidCommand("a card's bank account needs the link with banking")
    ledger_ref, holds, currency_code = feed.account(db, tenant_id, bank_account_id)
    wanted = "owed_on_a_card" if card_kind == CardKind.PAY_LATER else "our_money"
    if holds != wanted:
        raise InvalidCommand(
            "a pay-later card books on an account of what is owed on a card; a "
            "debit or prepaid card on an account of our money"
        )
    if currency_code != code:
        raise InvalidCommand("the bank account is in another currency than the card")
    if ledger_ref is None:
        if ledger_if_any() is not None:
            raise InvalidCommand("give the bank account its ledger account first")
        return None
    return UUID(ledger_ref)


def waiting_refusal(db: Session, tenant_id: UUID, ref: str) -> str | None:
    """Why ``ref`` can't be the account card spending waits on. It must be its
    own: every card's money passes through it, in two currencies, and it is
    never revalued."""
    try:
        account_id = UUID(ref)
    except ValueError:
        return None
    own = db.scalar(
        select(CompanyCard.id)
        .where(CompanyCard.tenant_id == tenant_id, CompanyCard.account_id == account_id)
        .limit(1)
    )
    why = (
        "is a company card's own account"
        if own is not None
        else clearing_refusal(db, tenant_id, ref)
    )
    for other, said in (
        (money.ADVANCE_ACCOUNT, "advances"),
        (CARD_RATE_ACCOUNT, "exchange difference"),
    ):
        # a private debt would cancel itself
        if str(resolve(db, other, tenant_id=tenant_id) or "").strip() == ref:
            why = why or f"is the {said} account"
    return why and (
        f"the account for card spending to explain must be its own: this one {why}"
    )


def _needs_approver(db: Session, tenant_id: UUID, people: People | None) -> None:
    """Card spending is never booked unseen: the claim process asks somebody and
    somebody may approve."""
    process = approval.CLAIM_PROCESS
    _, definition = get_definition(db, tenant_id=tenant_id, declaration=process)
    if not any(steps_ and not free for steps_, free in definition.routes):
        raise InvalidCommand(
            "the process for expense claims asks nobody: publish one that asks "
            "approvers before adding a card"
        )
    people = people or KernelPeople(db, tenant_id)
    if not people.holders(process.act_permission):
        raise InvalidCommand(
            "nobody may approve expense claims yet: give somebody that right "
            "before adding a card"
        )


def add_card(
    db: Session,
    tenant_id: UUID,
    command: NewCard,
    record_id: UUID | None = None,
    *,
    people: People | None = None,
) -> CompanyCard:
    name, issuer = command.name.strip(), command.issuer.strip()
    last_four = command.last_four.strip()
    no_card_number(name, issuer, last_four, command.expiry_month)
    if not name or not issuer:
        raise InvalidCommand("say the card's name and who issued it")
    if not re.fullmatch(r"[0-9]{4}", last_four):
        raise InvalidCommand("give exactly the last four digits of the card")
    if command.expiry_month and not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}", command.expiry_month
    ):
        raise InvalidCommand("give the expiry as year-month, 2027-05")
    code = command.currency_code.strip().upper()
    currency(code)
    if command.bank_account_id is not None:
        # one ledger account for one card: the bank account's, never another
        command = replace(
            command,
            account_id=_bank_ledger_account(
                db, tenant_id, command.bank_account_id, command.card_kind, code
            ),
        )
    if ledger_if_any() is not None:
        # every account a line of it can be booked to, before the first one
        waiting = account_of(db, tenant_id, CARD_WAITING_ACCOUNT)
        if why := waiting_refusal(db, tenant_id, str(waiting)):
            raise InvalidCommand(why)
        account_of(db, tenant_id, money.ADVANCE_ACCOUNT)
        if code != company_currency(db, tenant_id):
            account_of(db, tenant_id, CARD_RATE_ACCOUNT)
        if command.account_id is None:
            raise InvalidCommand("choose the ledger account the card's money is in")
        if command.account_id == waiting:
            raise InvalidCommand(
                "the card's own account can't be the one its spending waits on"
            )
    _needs_approver(db, tenant_id, people)
    row = CompanyCard(
        id=record_id or uuid4(),
        tenant_id=tenant_id,
        name=name[:160],
        card_kind=CardKind(command.card_kind).value,
        issuer=issuer[:160],
        last_four=last_four,
        expiry_month=command.expiry_month or None,
        currency_code=code,
        line_limit=command.line_limit,
        monthly_limit=command.monthly_limit,
        account_id=command.account_id,
        bank_account_id=command.bank_account_id,
        starts_on=command.starts_on,
        status=CardStatus.ACTIVE.value,
    )
    db.add(row)
    db.flush()
    return row


def hand_out(
    ctx: ListContext,
    card_id: UUID,
    person_id: UUID,
    day: date,
    *,
    people: People | None = None,
) -> None:
    money._allowed(ctx, MANAGE_RIGHT)
    card = _card(ctx.db, ctx.tenant_id, card_id)
    _needs_approver(ctx.db, ctx.tenant_id, people)
    if card.status == CardStatus.ENDED:
        raise InvalidLifecycle("this card has ended")
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if person_id in (left_before(ctx.db, ctx.tenant_id, today) or ()):
        raise InvalidLifecycle("this person has left")
    if ctx.db.scalar(
        select(CardHolding.id).where(
            CardHolding.tenant_id == ctx.tenant_id,
            CardHolding.card_id == card.id,
            func.coalesce(CardHolding.to_day, day) >= day,
        )
    ):
        raise Conflict("someone holds the card from or after that day: end that first")
    ctx.db.add(
        CardHolding(
            tenant_id=ctx.tenant_id,
            card_id=card.id,
            person_party_id=person_id,
            from_day=day,
        )
    )
    ctx.db.flush()
    # lines that waited for a holder from that day
    for line in ctx.db.scalars(
        select(CardLine).where(
            CardLine.tenant_id == ctx.tenant_id,
            CardLine.card_id == card.id,
            CardLine.holder_party_id.is_(None),
            CardLine.day >= day,
        )
    ):
        line.holder_party_id = person_id
    ctx.db.flush()


def end_holding(ctx: ListContext, card_id: UUID, day: date) -> None:
    money._allowed(ctx, MANAGE_RIGHT)
    card = _card(ctx.db, ctx.tenant_id, card_id)
    held = ctx.db.scalar(
        select(CardHolding).where(
            CardHolding.tenant_id == ctx.tenant_id,
            CardHolding.card_id == card.id,
            CardHolding.to_day.is_(None),
        )
    )
    if held is None or day < held.from_day:
        raise InvalidLifecycle("nobody holds the card from before that day")
    held.to_day = day
    _free_lines(ctx.db, held)
    ctx.db.flush()


def set_status(ctx: ListContext, card_id: UUID, status: CardStatus) -> None:
    """Blocking here does not block the card at its issuer."""
    money._allowed(ctx, MANAGE_RIGHT)
    card = _card(ctx.db, ctx.tenant_id, card_id)
    if card.status == CardStatus.ENDED:
        raise InvalidLifecycle("this card has ended")
    if status == CardStatus.ENDED:
        card.ends_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [steps.Step(card, status.value, "card_" + status.value, MANAGE_RIGHT)],
    )


# --- statement lines ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Said:
    """A line as a statement says it. ``amount`` is above zero."""

    day: date
    amount: Decimal
    direction: str
    source: str
    words: str = ""
    merchant: str = ""
    reference: str = ""
    #: Of a card in another currency: what the bank charged in ours.
    home_amount: Decimal | None = None


def _booking_days(day: date, today: date) -> list[date]:
    """The line's day; where its month is closed, the first day of each later
    month up to today, then today: the first that takes it."""
    found = [day]
    year, month = day.year, day.month
    while True:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        first = date(year, month, 1)
        if first > today:
            break
        found.append(first)
    if today > found[-1]:
        found.append(today)
    return found


def _rounding(line: CardLine) -> Decimal:
    """What the ledger's six places leave between the line's figure in the
    company's money and what its entry carries (amount times rate)."""
    if line.rate is None:
        return Decimal(0)
    carried = (line.amount * line.rate).quantize(Decimal("0.000001"), ROUND_HALF_UP)
    return line.booked_amount - carried


def _book_rounding(ctx: ListContext, line: CardLine, day: date) -> None:
    """Put on the exchange difference account at once, so that the waiting
    account holds exactly what is later taken off it."""
    left = _rounding(line)
    if not left:
        return
    waiting = line.waiting_account_id
    assert waiting is not None
    other = account_of(ctx.db, ctx.tenant_id, CARD_RATE_ACCOUNT)
    more = (left > 0) == (line.direction == OUT)
    debit, credit = (waiting, other) if more else (other, waiting)
    _move(ctx, "card_rounding", line.id, day, debit, credit, abs(left))


def _unbook_line(ctx: ListContext, line: CardLine, day: date, why: str) -> None:
    money._unbook(ctx, "card_line", line.id, day, why)
    if _rounding(line):
        money._unbook(ctx, "card_rounding", line.id, day, why)


def _require_booked(line: CardLine) -> None:
    """What takes a line off the waiting account needs it to be on it."""
    if line.booked_day is None and line.opening_by_party_id is not None:
        raise InvalidLifecycle("it was settled before the books: correct by a journal")
    if ledger_if_any() is not None and line.booked_day is None:
        raise InvalidLifecycle(
            f"the card line of {line.day} came in before there were books and was "
            "never booked: book it on the line first"
        )


def _taken_off(db: Session, line: CardLine) -> bool:
    """Something was already decided that takes this line off the waiting
    account: a claim, a private debt owed, a repayment, a claimed refund."""
    private = _private(db, line)
    if private is not None and private.status in (
        AdvanceStatus.PAID_OUT,
        AdvanceStatus.SETTLED,
    ):
        return True
    if any(
        claim.status not in (ClaimStatus.DRAFT, ClaimStatus.SUBMITTED)
        for _, claim in _claim_lines(db, line)
    ):
        return True
    return bool(
        db.scalar(
            select(AdvanceUse.id)
            .where(
                AdvanceUse.tenant_id == line.tenant_id,
                AdvanceUse.card_line_id == line.id,
                AdvanceUse.undone_on.is_(None),
            )
            .limit(1)
        )
        or db.scalar(
            select(CardRefund.id)
            .where(
                CardRefund.tenant_id == line.tenant_id,
                or_(
                    CardRefund.back_line_id == line.id,
                    CardRefund.bought_line_id == line.id,
                ),
                CardRefund.claim_line_id.is_not(None),
                CardRefund.undone_on.is_(None),
            )
            .limit(1)
        )
    )


def _no_entry(ctx: ListContext, line_id: UUID) -> tuple[CompanyCard, CardLine]:
    """A line taken in before there were books and nobody has said anything of."""
    money._allowed(ctx, STATEMENT_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    card = _card(ctx.db, ctx.tenant_id, line.card_id)
    if ledger_if_any() is None:
        raise InvalidLifecycle("there are no books here")
    if (
        line.booked_day is not None
        or line.opening_by_party_id is not None
        or line.status in (CardLineState.DOUBLE, CardLineState.REMOVED)
    ):
        raise InvalidLifecycle("this line has no entry to make")
    return card, line


def _unbooked(ctx: ListContext, line_id: UUID) -> tuple[CompanyCard, CardLine]:
    """A line with no entry, where it can still be booked or be in the opening
    balance: nothing was taken off it yet."""
    card, line = _no_entry(ctx, line_id)
    if _taken_off(ctx.db, line):
        raise InvalidLifecycle(
            "it was settled before there were books: say 'Settled before', or "
            "correct it by a journal"
        )
    if line.status == CardLineState.MATCHED and not ctx.db.scalar(
        select(CardRefund.id)
        .where(
            CardRefund.tenant_id == ctx.tenant_id,
            or_(
                CardRefund.back_line_id == line.id,
                CardRefund.bought_line_id == line.id,
            ),
            CardRefund.undone_on.is_(None),
        )
        .limit(1)
    ):
        raise InvalidLifecycle("our own payment to the card company is not booked")
    line.waiting_account_id = account_of(ctx.db, ctx.tenant_id, CARD_WAITING_ACCOUNT)
    return card, line


def settled_before(ctx: ListContext, line_id: UUID, reason: str) -> None:
    """Settled before there were books: nothing is booked, now or later, and who
    said so is kept. Said with no booked day, so no money check counts it."""
    why = _typed(reason)
    card, line = _no_entry(ctx, line_id)
    if not (_taken_off(ctx.db, line) or line.status == CardLineState.MATCHED):
        raise InvalidLifecycle("nothing was settled on it: book it")
    line.opening_by_party_id = money._person(ctx)
    line.note = f"Settled before the books: {why}. {line.note}".strip()[:500]
    steps.run(ctx.db, ctx.tenant_id, [steps.kept(card, STATEMENT_RIGHT)])
    ctx.db.flush()


def book_line(ctx: ListContext, line_id: UUID) -> None:
    """A line taken in before there were books, booked now."""
    card, line = _unbooked(ctx, line_id)
    if card.account_id is None:
        raise InvalidLifecycle("the card has no ledger account")
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [steps.kept(card, STATEMENT_RIGHT)],
        then=lambda: _book_line(ctx, card, line),
    )
    ctx.db.flush()


def in_opening(ctx: ListContext, line_id: UUID, entry: str) -> None:
    """The line already stands on the waiting account, in the opening balance:
    nothing is booked, and what takes it off later is. Who said so is kept."""
    said = _typed(entry)
    card, line = _unbooked(ctx, line_id)
    line.booked_day = line.day
    line.opening_by_party_id = money._person(ctx)
    line.note = f"In the opening balance: {said}. {line.note}".strip()[:500]
    steps.run(ctx.db, ctx.tenant_id, [steps.kept(card, STATEMENT_RIGHT)])
    ctx.db.flush()


def _not_opening(line: CardLine) -> None:
    """What would counter-book a line has no entry here to counter."""
    if line.opening_by_party_id is not None:
        raise InvalidLifecycle(
            "this line is in the opening balance: correct it by a journal"
        )


def _waiting_accounts(db: Session, tenant_id: UUID) -> list[str]:
    """Booked in the card's currency and cleared in ours, so its balance in a
    foreign currency never returns to nought: never revalued."""
    named = resolve(db, CARD_WAITING_ACCOUNT, tenant_id=tenant_id).strip()
    found = db.scalars(
        select(CardLine.waiting_account_id)
        .where(
            CardLine.tenant_id == tenant_id,
            CardLine.waiting_account_id.is_not(None),
        )
        .distinct()
    )
    held = [str(account) for account in found]
    return [*held, named] if named else held


declare_unrevalued_accounts(_waiting_accounts)


def _move(
    ctx: ListContext,
    kind: str,
    document_id: UUID,
    day: date,
    debit: UUID,
    credit: UUID,
    amount: Decimal,
    currency_code: str = "",
    rate: Decimal | None = None,
) -> None:
    """In the company's money, or in ``currency_code`` at ``rate``."""
    the_ledger().book(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner=OWNER,
        kind=kind,
        document_id=document_id,
        entry=Entry(
            day=day,
            currency=currency_code or company_currency(ctx.db, ctx.tenant_id),
            rate=rate,
            lines=(Line(debit, debit=amount), Line(credit, credit=amount)),
        ),
        actor_id=ctx.actor_id,
    )


def _book_line(ctx: ListContext, card: CompanyCard, line: CardLine) -> None:
    waiting = line.waiting_account_id
    assert waiting is not None and card.account_id is not None
    out = line.direction == OUT
    debit, credit = (waiting, card.account_id)
    if not out:
        debit, credit = credit, debit
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    days = _booking_days(line.day, today)
    for number, day in enumerate(days, start=1):
        try:
            with ctx.db.begin_nested():
                # another currency: in the card's own, so that its account and
                # a revaluation see what was spent
                _move(
                    ctx,
                    "card_line",
                    line.id,
                    day,
                    debit,
                    credit,
                    line.booked_amount if line.rate is None else line.amount,
                    "" if line.rate is None else line.currency_code,
                    line.rate,
                )
        except MonthRefused:
            # anything else is said at once: no other day would help
            if number == len(days):
                raise
            continue
        _book_rounding(ctx, line, day)
        line.booked_day = day
        if day != line.day:
            line.note = (
                f"Booked on {day}: the month of {line.day} is closed. {line.note}"
            ).strip()[:500]
        return


def _limits(db: Session, card: CompanyCard, said: Said) -> str:
    if said.direction != OUT:
        return ""
    if card.line_limit and said.amount > card.line_limit:
        return "Over the card's limit for one line."
    if card.monthly_limit:
        spent = db.scalar(
            select(func.coalesce(func.sum(CardLine.amount), 0)).where(
                CardLine.tenant_id == card.tenant_id,
                CardLine.card_id == card.id,
                CardLine.direction == OUT,
                CardLine.status.not_in(("double", "removed")),
                CardLine.day >= said.day.replace(day=1),
                CardLine.day <= said.day,
            )
        )
        if Decimal(spent) + said.amount > card.monthly_limit:
            return "Over the card's limit for the month."
    return ""


def add_lines(
    ctx: ListContext,
    card_id: UUID,
    lines: Sequence[Said],
    *,
    key: Key | None = None,
) -> list[CardLine]:
    """Take statement lines in and book each, all or none. A line already taken
    in (the same ``source``) is refused. ``key``: the importer's, whose command
    then asks the right; without it the signed-in person presses."""
    if key is None:
        money._allowed(ctx, STATEMENT_RIGHT)
    card = _card(ctx.db, ctx.tenant_id, card_id)
    if not lines:
        raise InvalidCommand("there is no line to take in")
    books = ledger_if_any() is not None
    waiting = None
    if books:
        waiting = account_of(ctx.db, ctx.tenant_id, CARD_WAITING_ACCOUNT)
        if card.account_id is None:
            raise InvalidLifecycle("the card has no ledger account")
    home = company_currency(ctx.db, ctx.tenant_id)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if books and card.bank_account_id is not None:
        owed_on = _bank_ledger_account(
            ctx.db,
            ctx.tenant_id,
            card.bank_account_id,
            card.card_kind,
            card.currency_code,
        )
        if owed_on != card.account_id:
            raise InvalidLifecycle(
                "the card's bank account books on another ledger account now"
            )
    end_leavers(ctx.db, ctx.tenant_id, today)  # a leaver holds no later line
    found: list[CardLine] = []
    for said in lines:
        no_card_number(said.words, said.merchant, said.reference)
        money._money(said.amount, card.currency_code)
        if said.day > today or said.day < card.starts_on:
            raise InvalidCommand(f"{said.day} is before the card or after today")
        if ctx.db.scalar(
            select(CardLine.id).where(
                CardLine.tenant_id == ctx.tenant_id, CardLine.source == said.source
            )
        ):
            raise Conflict(
                f"already taken in: {said.day} {said.amount} {said.reference}"
            )
        line = CardLine(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            card_id=card.id,
            day=said.day,
            direction=CardLineDirection(said.direction).value,
            amount=said.amount,
            currency_code=card.currency_code,
            booked_amount=said.amount,
            booked_currency=home,
            words=(said.words or said.merchant or said.reference or "Card line")[:500],
            merchant=said.merchant[:200],
            reference=said.reference[:200],
            note=_limits(ctx.db, card, said),
            source=said.source[:200],
            status=CardLineState.TO_EXPLAIN.value,
            holder_party_id=holder_on(ctx.db, ctx.tenant_id, card.id, said.day),
            waiting_account_id=waiting,
        )
        if card.currency_code != home:
            # the bank's own figure: no rate is worked out here
            if said.home_amount is None or said.home_amount <= 0:
                raise InvalidCommand(f"{said.day}: say what the bank charged in {home}")
            money._money(said.home_amount, home)
            line.booked_amount = said.home_amount
            # what follows from the bank's two figures, for the books entry
            line.rate = (said.home_amount / said.amount).quantize(
                Decimal("0.0000000001"), ROUND_HALF_UP
            )
            # what the two figures make, to be seen beside them
            at = f"{line.rate:,.2f} {home} to 1 {card.currency_code}."
            line.note = f"At {at} {line.note}".strip()[:500]
        ctx.db.add(line)
        ctx.db.flush()
        found.append(line)

    def booking() -> None:
        if books:
            for line in found:
                _book_line(ctx, card, line)

    pressed = [steps.kept(card, STATEMENT_RIGHT)]
    if key is None:
        steps.run(ctx.db, ctx.tenant_id, pressed, then=booking)
    else:
        command, told = steps.command_of(ctx.db, pressed, then=True)
        run_command(ctx, command, told, key, then=booking)
    ctx.db.flush()
    return found


def said_lines(
    card_id: UUID,
    rows: Sequence[tuple[date, Decimal, str, str, str, str, Decimal | None]],
) -> list[Said]:
    """``(day, amount, out or in, reference, merchant, words, charged in our
    currency)`` of one statement as lines. The same statement gives the same
    sources, pasted or imported."""
    seen: dict[str, int] = {}
    found = []
    for day, amount, direction, reference, merchant, words, home in rows:
        no_card_number(reference, merchant, words)
        key = f"{day}|{amount.normalize():f}|{direction}|{reference}|{merchant}"
        # two equal purchases on one statement are two lines
        seen[key] = seen.get(key, 0) + 1
        digest = sha256(f"{key}|{seen[key]}".encode()).hexdigest()
        found.append(
            Said(
                day,
                amount,
                direction,
                source=f"file:{card_id}:{digest}",
                reference=reference,
                merchant=merchant,
                words=words,
                home_amount=home,
            )
        )
    return found


def parse_statement(card_id: UUID, text: str, *, foreign: bool = False) -> list[Said]:
    """Pasted statement lines, one each: ``date,amount,out|in,reference,
    merchant,words``. Of a card in another currency the amount charged in ours
    comes before the words."""
    no_card_number(text)
    rows = []
    for number, row in enumerate(csv.reader(StringIO(text.strip())), start=1):
        if not any(cell.strip() for cell in row):
            continue
        cells = [cell.strip() for cell in row] + [""] * 7
        try:
            day = date.fromisoformat(cells[0])
            amount = Decimal(cells[1])
            direction = CardLineDirection(cells[2].lower()).value
            charged = Decimal(cells[5]) if foreign else None
        except (ValueError, InvalidOperation):
            raise InvalidCommand(
                f"line {number}: write date,amount,out or in,reference,merchant,"
                + ("charged in our currency," if foreign else "")
                + "words"
            ) from None
        words = ",".join(c for c in cells[6 if foreign else 5 :] if c)
        rows.append((day, amount, direction, cells[3], cells[4], words, charged))
    return said_lines(card_id, rows)


def import_statement(ctx: ListContext, card_id: UUID, text: str) -> list[CardLine]:
    """One road per card: a card whose lines come from banking takes no file."""
    card = _card(ctx.db, ctx.tenant_id, card_id)
    if card.bank_account_id is not None:
        raise InvalidLifecycle("this card's lines come from its bank account")
    foreign = card.currency_code != company_currency(ctx.db, ctx.tenant_id)
    return add_lines(ctx, card_id, parse_statement(card_id, text, foreign=foreign))


# --- the claim paid by company card ------------------------------------------


def card_categories(db: Session, tenant_id: UUID) -> set[str]:
    """The codes a card may be used for; empty: every category."""
    said = resolve(db, CARD_CATEGORIES, tenant_id=tenant_id)
    return {code.strip().upper() for code in str(said).split(",") if code.strip()}


def _whole(db: Session, item: ExpenseClaimLine) -> Decimal:
    """What the purchase came to: of a card line the whole of it, so that a
    private part hides nothing."""
    if item.card_line_id is not None:
        line = db.get(CardLine, item.card_line_id)
        if line is not None:
            return line.booked_amount
    return item.claimed_amount


def _twins(
    db: Session, tenant_id: UUID, claim: ExpenseClaim
) -> list[tuple[ExpenseClaimLine, ExpenseClaimLine, ExpenseClaim]]:
    """``(mine, theirs, their claim)``: the same amount claimed by the same
    person with the other kind of money (card against own) within some days."""
    days = int(resolve(db, SAME_AMOUNT_DAYS, tenant_id=tenant_id))
    if days <= 0:
        return []
    span = timedelta(days=days)
    card = claim.paid_by == PaidBy.COMPANY_CARD.value
    other = PaidBy.PERSON if card else PaidBy.COMPANY_CARD
    found = []
    for item in claim.lines:
        amount = _whole(db, item)
        rows = db.execute(
            select(ExpenseClaimLine, ExpenseClaim)
            .join(ExpenseClaim, ExpenseClaim.id == ExpenseClaimLine.claim_id)
            .where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.claimant_party_id == claim.claimant_party_id,
                ExpenseClaim.paid_by == other.value,
                ExpenseClaim.status.not_in(_LET_GO),
                ExpenseClaimLine.expense_date.between(
                    item.expense_date - span, item.expense_date + span
                ),
            )
            .order_by(ExpenseClaim.reference, ExpenseClaimLine.sequence)
        ).all()
        found += [
            (item, theirs, their_claim)
            for theirs, their_claim in rows
            if _whole(db, theirs) == amount
        ]
    return found


def _shown(line: ExpenseClaimLine, claim: ExpenseClaim) -> str:
    """One side of the two, as an approver reads it."""
    money_used = (
        "company card" if claim.paid_by == PaidBy.COMPANY_CARD.value else "own money"
    )
    return (
        f"{claim.reference}, {money_used}: {line.expense_date}, "
        f"{line.claimed_amount:,.2f} {claim.currency_code}, {line.description}"
    )


def side_by_side(
    db: Session, tenant_id: UUID, claim: ExpenseClaim
) -> tuple[tuple[str, str], ...]:
    """What the approver reads: each such line of this claim, and next to it the
    other one."""
    return tuple(
        pair
        for mine, theirs, their_claim in _twins(db, tenant_id, claim)
        for pair in (
            ("Same amount: this claim", _shown(mine, claim)),
            ("Also claimed", _shown(theirs, their_claim)),
        )
    )


def same_purchase(db: Session, tenant_id: UUID, claim: ExpenseClaim) -> bool:
    """When a claim is handed in: said on both claims' lines, or refused. True
    where approvers must look."""
    for item in claim.lines:
        item.same_amount_note = None
    found = _twins(db, tenant_id, claim)
    if found and resolve(db, SAME_AMOUNT, tenant_id=tenant_id) == "refuse":
        raise Conflict(
            f"the same amount is on {found[0][2].reference}, paid with other money"
        )
    for mine, theirs, their_claim in found:
        mine.same_amount_note = (
            f"Also claimed: {_shown(theirs, their_claim)}. Look before approving."
        )[:500]
        if their_claim.status in (ClaimStatus.DRAFT, ClaimStatus.SUBMITTED):
            theirs.same_amount_note = f"Also claimed: {_shown(mine, claim)}."[:500]
    db.flush()
    return bool(found)


def claim_line(
    ctx: ListContext,
    line_id: UUID,
    *,
    category_id: UUID,
    description: str,
    tax: Decimal = Decimal(0),
    private_part: Decimal = Decimal(0),
) -> ExpenseClaimLine:
    """Say what a card line was for. It goes on the holder's draft claim paid
    by company card; a private part becomes money they owe back."""
    from dotmac_expenses.service import add_own_line, create_claim

    no_card_number(description)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    actor = _theirs_or_manager(ctx, line)
    left = _open_out(ctx.db, line)
    holder = line.holder_party_id
    assert holder is not None
    if allowed := card_categories(ctx.db, ctx.tenant_id):
        category = ctx.db.get(ExpenseCategory, category_id)
        if category is None or category.code.upper() not in allowed:
            raise InvalidCommand("a company card is not used for this category")
    if private_part < 0 or private_part >= left:
        raise InvalidCommand("the private part is less than what is left of the line")
    amount = left - private_part
    draft = ClaimLineDraft(
        category_id=category_id,
        description=description,
        claimed_amount=amount,
        expense_date=line.day,
        tax_amount=tax,
        vendor_name=line.merchant or None,
    )
    scope = TenantScope(ctx.tenant_id)
    claim = ctx.db.scalar(
        select(ExpenseClaim)
        .where(
            ExpenseClaim.tenant_id == ctx.tenant_id,
            ExpenseClaim.claimant_party_id == holder,
            ExpenseClaim.paid_by == PaidBy.COMPANY_CARD.value,
            ExpenseClaim.currency_code == line.booked_currency,
            ExpenseClaim.status == ClaimStatus.DRAFT,
        )
        .order_by(ExpenseClaim.created_at)
        .limit(1)
        .with_for_update()
    )
    if claim is None:
        claim = create_claim(
            ctx.db,
            scope=scope,
            command=CreateClaim(
                reference=None,
                claimant_party_id=holder,
                purpose="Company card spending",
                claim_date=company_day(ctx.db, ctx.tenant_id, ctx.now),
                currency_code=line.booked_currency,
                lines=(),
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        )
        claim.paid_by = PaidBy.COMPANY_CARD.value
        ctx.db.flush()
    if actor != holder:
        claim.explained_by_party_id = actor
    made = add_own_line(
        ctx.db,
        scope=scope,
        claim_id=claim.id,
        line_id=uuid4(),
        draft=draft,
        card_line_id=line.id,
    )
    if actor != holder:
        made.explained_by_party_id = actor
    line.claim_line_id = made.id
    ctx.db.flush()
    if private_part:
        make_private(ctx, line.id, private_part)  # sets the line's status
    else:
        _run(ctx.db, ctx.tenant_id, _to(line, _state_of(ctx.db, line)))
    return made


def _release(db: Session, line: CardLine, **without: UUID) -> list[steps.Step]:
    left = _claim_lines(db, line, **without)
    line.claim_line_id = left[-1][0].id if left else None
    return _to(line, _state_of(db, line, **without))


def release_claim_line(
    db: Session, tenant_id: UUID, claim_line_id: UUID
) -> list[steps.Step]:
    """The claim line lets its card line go. The steps are for the caller's one
    command."""
    item = db.get(ExpenseClaimLine, claim_line_id)
    if item is None or item.card_line_id is None:
        return []
    line = _line(db, tenant_id, item.card_line_id)
    return _release(db, line, without_line=claim_line_id)


def release_claim(db: Session, claim: ExpenseClaim) -> list[steps.Step]:
    """The claim no longer holds its card lines."""
    if claim.paid_by != PaidBy.COMPANY_CARD.value:
        return []
    return [
        move
        for card_line_id in dict.fromkeys(x.card_line_id for x in claim.lines)
        if card_line_id is not None
        for move in _release(
            db, _line(db, claim.tenant_id, card_line_id), without_claim=claim.id
        )
    ]


def retake_claim(db: Session, claim: ExpenseClaim) -> list[steps.Step]:
    """A reopened claim takes its card lines again, unless they were used."""
    if claim.paid_by != PaidBy.COMPANY_CARD.value:
        return []
    wanted: dict[UUID, list[ExpenseClaimLine]] = {}
    for item in claim.lines:
        assert item.card_line_id is not None
        wanted.setdefault(item.card_line_id, []).append(item)
    moves: list[steps.Step] = []
    for card_line_id, items in wanted.items():
        line = _line(db, claim.tenant_id, card_line_id)
        total = sum((x.claimed_amount for x in items), Decimal(0))
        free = unexplained(db, line, without_claim=claim.id)
        if line.status in (CardLineState.DISPUTED,) or free < total:
            raise Conflict("a card line of this claim is explained elsewhere now")
        line.claim_line_id = items[-1].id
        status = CardLineState.TO_EXPLAIN if free > total else CardLineState.IN_CLAIM
        moves += _to(line, status.value)
    return moves


def waiting_account(db: Session, claim: ExpenseClaim) -> UUID:
    """The waiting account the claim's card lines stand in."""
    lines = db.scalars(
        select(CardLine).where(
            CardLine.tenant_id == claim.tenant_id,
            CardLine.id.in_([x.card_line_id for x in claim.lines]),
        )
    ).all()
    for line in lines:
        _require_booked(line)
    found = {line.waiting_account_id for line in lines}
    found.discard(None)
    if len(found) > 1:
        raise InvalidLifecycle(
            "the waiting account was changed between these card lines: claim them apart"
        )
    if found:
        return found.pop()
    return account_of(db, claim.tenant_id, CARD_WAITING_ACCOUNT)


def accept_no_proof(ctx: ListContext, line_id: UUID, reason: str) -> None:
    """The card manager says no receipt can be had, and why. The claim still
    goes to both approvers, who see it."""
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    if line.claim_line_id is None:
        raise InvalidLifecycle("claim the line first")
    item = ctx.db.get(ExpenseClaimLine, line.claim_line_id)
    claim = ctx.db.get(ExpenseClaim, item.claim_id)
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only on a draft claim")
    if money._person(ctx) == claim.claimant_party_id:
        raise NotPermitted("someone else accepts it for your own spending")
    item.no_proof_reason = _typed(reason)[:500]
    item.notes = f"No proof, accepted: {item.no_proof_reason}"
    item.explained_by_party_id = money._person(ctx)
    claim.explained_by_party_id = money._person(ctx)
    ctx.db.flush()


# --- private spending --------------------------------------------------------


def make_private(
    ctx: ListContext, line_id: UUID, amount: Decimal | None = None
) -> CashAdvance:
    """Private spending on the card: money its holder owes back. Their own word
    makes the debt at once; anyone else's goes to two approvers, and nothing is
    owed until then."""
    line = _line(ctx.db, ctx.tenant_id, line_id)
    actor = _theirs_or_manager(ctx, line)
    holder = line.holder_party_id
    if line.direction != OUT or holder is None:
        raise InvalidLifecycle("only money that went out, on a day somebody held it")
    if _private(ctx.db, line) is not None:
        raise Conflict("this line already has a private part")
    if line.status not in (CardLineState.TO_EXPLAIN, CardLineState.IN_CLAIM):
        raise InvalidLifecycle("this line is not waiting to be explained")
    left = unexplained(ctx.db, line)
    _require_booked(line)
    value = left if amount is None else amount
    if value <= 0 or value > left:
        raise InvalidCommand("more than is left of the line")
    money._money(value, line.booked_currency)
    record_id = uuid4()
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    own = actor == holder
    row = CashAdvance(
        id=record_id,
        tenant_id=ctx.tenant_id,
        reference=money._next_advance_number(ctx, record_id, today),
        person_party_id=holder,
        requested_by_id=actor,
        kind=AdvanceKind.PRIVATE_CARD.value,
        card_line_id=line.id,
        said_by_party_id=actor if own else None,
        purpose=f"Private use of a company card, {line.day} {line.merchant}"[:500],
        requested_on=today,
        currency_code=line.booked_currency,
        amount=value,
        status=AdvanceStatus.DRAFT,
    )
    ctx.db.add(row)
    ctx.db.flush()
    line.advance_id = row.id
    ctx.db.flush()
    moves = _to(line, _state_of(ctx.db, line), "private")
    if own:
        _debt(ctx, row, line, today, moves)
    else:
        _run(ctx.db, ctx.tenant_id, moves)
        advance_approval.submit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            advance_id=row.id,
            actor=actor,
            people=money.KernelPeople(ctx.db, ctx.tenant_id),
        )
    return row


def _debt(
    ctx: ListContext,
    row: CashAdvance,
    line: CardLine,
    day: date,
    moves: list[steps.Step],
) -> None:
    payment_id = uuid4()
    waiting = line.waiting_account_id
    books = waiting is not None and ledger_if_any() is not None
    advances = None
    if books:
        advances = account_of(ctx.db, ctx.tenant_id, money.ADVANCE_ACCOUNT)

    def booking() -> None:
        if books:
            assert advances is not None and waiting is not None
            _move(ctx, "advance", payment_id, day, advances, waiting, row.amount)

    steps.run(
        ctx.db,
        ctx.tenant_id,
        [
            steps.Step(
                row,
                AdvanceStatus.PAID_OUT.value,
                "advance_paid_out",
                HOLDER_RIGHT,
                {
                    "payment_id": payment_id,
                    "paid_on": day,
                    "approved_amount": row.amount,
                },
                own=(CashAdvance, "submit"),
            ),
            *moves,
        ],
        then=booking,
    )
    tell_private(ctx.db, ctx.tenant_id, row)


_TOLD: list[Callable[[Session, UUID, CashAdvance], None]] = []


def use_private_notice(tell: Callable[[Session, UUID, CashAdvance], None]) -> None:
    _TOLD[:] = [tell]


def tell_private(db: Session, tenant_id: UUID, row: CashAdvance) -> None:
    for tell in _TOLD:
        tell(db, tenant_id, row)


def approved_private(
    db: Session, row: CashAdvance, actor: UUID
) -> tuple[str, dict[str, object], Callable[[], None]]:
    """Both approvers said yes: the debt exists now. For the approval's own
    command: the status, its fields and the entry."""
    line = db.get(CardLine, row.card_line_id)
    assert line is not None
    day = company_day(db, row.tenant_id, _now())
    payment_id = uuid4()
    amount = row.approved_amount or row.amount
    fields: dict[str, object] = {
        "approved_amount": amount,
        "approved_by_id": actor,
        "payment_id": payment_id,
        "paid_on": day,
    }
    waiting = line.waiting_account_id
    books = waiting is not None and ledger_if_any() is not None
    advances = account_of(db, row.tenant_id, money.ADVANCE_ACCOUNT) if books else None

    def booking() -> None:
        if not books:
            return
        assert advances is not None and waiting is not None
        the_ledger().book(
            db,
            tenant_id=row.tenant_id,
            owner=OWNER,
            kind="advance",
            document_id=payment_id,
            entry=Entry(
                day=day,
                currency=row.currency_code,
                lines=(
                    Line(advances, debit=amount),
                    Line(waiting, credit=amount),
                ),
            ),
            actor_id=str(actor),
        )
        tell_private(db, row.tenant_id, row)

    return AdvanceStatus.PAID_OUT.value, fields, booking


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


def release_advance(db: Session, row: CashAdvance) -> list[steps.Step]:
    """A private debt rejected or cancelled: its line waits again. The steps are
    for the caller's one command."""
    if row.kind != AdvanceKind.PRIVATE_CARD.value or row.card_line_id is None:
        return []
    line = _line(db, row.tenant_id, row.card_line_id)
    if line.advance_id != row.id:
        return []
    line.advance_id = None
    return _to(line, _state_of(db, line), "private")


def not_private(ctx: ListContext, line_id: UUID, reason: str) -> None:
    """It was the company's after all: the debt is counter-booked while nothing
    of it was paid back."""
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    why = _typed(reason)
    if line.advance_id is None:
        raise InvalidLifecycle("this line has no private part")
    row = money._advance(ctx, line.advance_id)
    if row.status != AdvanceStatus.PAID_OUT or row.payment_id is None:
        raise InvalidLifecycle("only a private debt that stands unpaid is taken back")
    if money.advance_left(ctx.db, ctx.tenant_id, row) != row.approved_amount:
        raise InvalidLifecycle("part of it is paid back: undo that first")
    if money._person(ctx) == row.person_party_id:
        raise NotPermitted("someone else takes back your own private debt")
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    paid = row.payment_id
    books = line.waiting_account_id is not None and ledger_if_any() is not None

    def booking() -> None:
        if books:
            money._unbook(ctx, "advance", paid, day, why)

    line.advance_id = None
    ctx.db.flush()
    back = _state_of(ctx.db, line)
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [
            steps.Step(
                row,
                AdvanceStatus.CANCELLED.value,
                "advance_cancelled",
                MANAGE_RIGHT,
                {"taken_back_on": day, "decision_reason": why},
            ),
            *_to(line, back),
        ],
        then=booking,
    )
    ctx.db.flush()


# --- money back, disputes, doubles -------------------------------------------


def _money_back(ctx: ListContext, line_id: UUID) -> CardLine:
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    if line.direction != IN or line.status != CardLineState.TO_EXPLAIN:
        raise InvalidLifecycle("only money back that is not explained")
    return line


def _difference(ctx: ListContext, waiting: UUID, amount: Decimal) -> list[Line]:
    """Money back worth more (or less) than the purchase, by the bank's own
    figures: the rest is exchange gain (or loss)."""
    if not amount:
        return []
    other = account_of(ctx.db, ctx.tenant_id, CARD_RATE_ACCOUNT)
    if amount > 0:
        return [Line(waiting, debit=amount), Line(other, credit=amount)]
    return [Line(other, debit=-amount), Line(waiting, credit=-amount)]


def _refunds_of(db: Session, line: CardLine) -> list[CardRefund]:
    """The refunds of one purchase that stand."""
    return list(
        db.scalars(
            select(CardRefund).where(
                CardRefund.tenant_id == line.tenant_id,
                CardRefund.bought_line_id == line.id,
                CardRefund.undone_on.is_(None),
            )
        )
    )


def _share_of(row: CardRefund, bought: CardLine) -> Decimal:
    return bought.booked_amount if row.share_booked is None else row.share_booked


def _not_refunded(db: Session, line: CardLine) -> None:
    if _refunds_of(db, line):
        raise InvalidLifecycle("part of it was refunded: undo that first")


def _part_of(
    total: Decimal,
    share: Decimal,
    of: Decimal,
    before: Decimal,
    took: Decimal,
    unit: Decimal,
) -> Decimal:
    """``total`` tax for this ``share`` of ``of``. ``before`` and ``took``: what
    the standing refunds gave back and really took; the last takes the rest."""
    if before + share >= of:
        return total - took
    return min((total * share / of).quantize(unit, ROUND_HALF_UP), total - took)


#: The parts of a purchase that are not a claim line.
PRIVATE_PART, UNCLAIMED_PART = "private", "unclaimed"


@dataclass(frozen=True)
class _Part:
    """What of a purchase can still be given back: one claim line, the holder's
    private spending, or what nobody claimed."""

    code: str
    left: Decimal
    item: ExpenseClaimLine | None = None
    claim: ExpenseClaim | None = None


def _parts(db: Session, bought: CardLine) -> list[_Part]:
    earlier = _refunds_of(db, bought)
    found: list[_Part] = []
    for item, claim in _claim_lines(db, bought):
        if claim.status != ClaimStatus.APPROVED:
            raise InvalidLifecycle("decide or cancel its claim first")
        given = sum(
            (_share_of(x, bought) for x in earlier if x.claim_line_id == item.id),
            Decimal(0),
        )
        left = (item.approved_amount or Decimal(0)) - given
        found.append(_Part(str(item.id), left, item, claim))
    debt = _private(db, bought)
    if debt is not None:
        if debt.status not in (AdvanceStatus.PAID_OUT, AdvanceStatus.SETTLED):
            raise InvalidLifecycle("decide the private spending first")
        owed = money.advance_left(db, bought.tenant_id, debt)
        found.append(_Part(PRIVATE_PART, owed))
    found.append(_Part(UNCLAIMED_PART, unexplained(db, bought)))
    return [x for x in found if x.left > 0]


def _came_back(
    ctx: ListContext, back: CardLine, bought: CardLine, part: str
) -> tuple[list[tuple[_Part, Decimal]], bool]:
    """Which parts this money back answers, each with its amount in our money,
    and whether nothing of the purchase is then left. Where it can't be told,
    the person says; nothing is assumed."""
    earlier = _refunds_of(ctx.db, bought)
    # in the card's own currency; ours may differ by the bank's rate
    given = sum(
        (
            _line(ctx.db, ctx.tenant_id, x).amount
            for x in {r.back_line_id for r in earlier}
        ),
        Decimal(0),
    )
    left = bought.amount - given
    if back.amount > left:
        raise InvalidLifecycle("more than is left of the purchase")
    parts = _parts(ctx.db, bought)
    if not parts:
        raise InvalidLifecycle("nothing of that purchase is left to refund")
    rest = bought.booked_amount - sum(
        (_share_of(x, bought) for x in earlier), Decimal(0)
    )
    unit = Decimal(1).scaleb(-currency(bought.booked_currency).minor_units)
    share = (
        rest
        if back.amount == left
        else (rest * back.amount / left).quantize(unit, ROUND_HALF_UP)
    )
    total = sum((x.left for x in parts), Decimal(0))
    if back.amount == left and not part:
        if total != share:
            raise InvalidLifecycle(
                "part of this purchase is neither claimed, private nor left to "
                "explain (a lowered claim, or private spending partly repaid): "
                "say which part, with its own amount"
            )
        return [(x, x.left) for x in parts], True
    if part:
        chosen = [x for x in parts if x.code == part]
        if not chosen:
            raise InvalidCommand("that part has nothing left to refund")
    elif len(parts) == 1:
        chosen = parts
    else:
        raise InvalidCommand("say which part of the purchase came back")
    (one,) = chosen
    if share > one.left:
        if share - one.left > unit:
            raise InvalidLifecycle("more than is left of that part")
        # the proportion rounded past what the part has: take what it has
        share = one.left
    return [(one, share)], total == share and total == rest


def _claim_refund(
    ctx: ListContext,
    bought: CardLine,
    row: CardRefund,
    one: _Part,
    share: Decimal,
    day: date,
    books: bool,
) -> tuple[list[Line], bool]:
    """The entry lines that take this share off a claim line's cost and tax, and
    whether the whole of its tax is to be taken back."""
    item, claim = one.item, one.claim
    assert item is not None and claim is not None
    claimed = item.approved_amount
    once = f"refund:{row.id}"
    booked = ctx.db.scalar(
        select(ClaimLiabilityLine)
        .join(ClaimLiability, ClaimLiability.id == ClaimLiabilityLine.liability_id)
        .where(
            ClaimLiabilityLine.tenant_id == ctx.tenant_id,
            ClaimLiabilityLine.claim_line_id == item.id,
            ClaimLiability.status != "reversed",
        )
    )
    standing = [x for x in _refunds_of(ctx.db, bought) if x.claim_line_id == item.id]
    before = sum((_share_of(x, bought) for x in standing), Decimal(0))
    took = sum((x.tax_taken or Decimal(0) for x in standing), Decimal(0))
    charged_took = sum((x.tax_charged or Decimal(0) for x in standing), Decimal(0))
    unit = Decimal(1).scaleb(-currency(bought.booked_currency).minor_units)
    whole = share == claimed
    charged = (item.tax_amount or Decimal(0)) * claimed / item.claimed_amount
    charged = charged.quantize(unit, ROUND_HALF_UP)
    part_tax = _part_of(charged, share, claimed, before, charged_took, unit)
    tax_share = Decimal(0)
    if booked is not None:
        tax_share = _part_of(booked.tax_amount, share, claimed, before, took, unit)
    if not whole:
        said = take_back_tax_part(
            ctx.db,
            ctx.tenant_id,
            item,
            share - part_tax,
            part_tax,
            claim.currency_code,
            day,
            ctx.now,
            once,
        )
        tax_share = tax_share if said is None else said
    row.claim_line_id = item.id
    row.tax_taken = tax_share
    row.tax_charged = part_tax
    lines: list[Line] = []
    if books and booked is not None:
        waiting = bought.waiting_account_id
        assert waiting is not None
        lines = [Line(waiting, debit=share)]
        if share != tax_share:
            lines.append(
                Line(UUID(booked.expense_account_ref), credit=share - tax_share)
            )
        if tax_share:
            lines.append(Line(UUID(booked.tax_account_ref), credit=tax_share))
    return lines, whole


def refund(ctx: ListContext, line_id: UUID, of_line_id: UUID, part: str = "") -> None:
    """Money back for one purchase: all of it, or ``part`` of it (a claim line,
    the private spending, what nobody claimed), with cost and tax in
    proportion."""
    back = _money_back(ctx, line_id)
    bought = _line(ctx.db, ctx.tenant_id, of_line_id)
    if bought.card_id != back.card_id or bought.direction != OUT:
        raise InvalidCommand("choose a purchase of this card")
    _require_booked(back)
    _require_booked(bought)
    came, nothing_left = _came_back(ctx, back, bought, part)
    debt = _private(ctx.db, bought)
    if [x.code for x, _ in came] == [PRIVATE_PART]:
        # the holder's own spending came back: it pays what they owe
        assert debt is not None
        repayment(ctx, back.id, debt.id)
        return
    if any(x.code == UNCLAIMED_PART for x, _ in came) and (
        bought.status == CardLineState.DISPUTED
    ):
        raise InvalidLifecycle("say the dispute is over first")
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    card = _card(ctx.db, ctx.tenant_id, back.card_id)
    waiting = back.waiting_account_id
    books = waiting is not None and ledger_if_any() is not None
    difference = back.booked_amount - sum((share for _, share in came), Decimal(0))
    company = [(x, share) for x, share in came if x.code != PRIVATE_PART]
    rows: list[CardRefund] = []
    entries: list[tuple[CardRefund, list[Line]]] = []
    whole_tax: list[tuple[ExpenseClaimLine, str]] = []
    for number, (one, share) in enumerate(company, start=1):
        row = CardRefund(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            back_line_id=back.id,
            bought_line_id=bought.id,
            share_booked=share,
            # what of the money back this row answers: the last takes the rates'
            # difference
            back_booked=share + (difference if number == len(company) else 0),
            refunded_on=day,
        )
        lines: list[Line] = []
        if one.item is not None:
            lines, whole = _claim_refund(ctx, bought, row, one, share, day, books)
            if whole:
                whole_tax.append((one.item, f"refund:{row.id}"))
        if books and (lines or one.item is None):
            assert waiting is not None
            lines += _difference(ctx, waiting, row.back_booked - row.share_booked)
        row.booked = bool(lines)
        rows.append(row)
        entries.append((row, lines))
    ctx.db.add_all(rows)
    ctx.db.flush()
    for item, once in whole_tax:
        take_back_tax_line(ctx.db, ctx.tenant_id, item, day, ctx.now, once)
    moves = _to(back, CardLineState.MATCHED.value)
    back.matched_line_id = bought.id
    back.cleared_on = day
    if nothing_left:
        moves += _to(bought, CardLineState.MATCHED.value)
        bought.matched_line_id = back.id
        bought.cleared_on = day
    repaid: Callable[[], None] | None = None
    for one, share in came:
        if one.code == PRIVATE_PART:
            assert debt is not None
            advance, repaid, _ = _repaid_by_card(ctx, back, debt.id, share, day)
            money._settled_or_not(ctx, advance, moves)
    # part came back and nothing may be left to explain: it leaves that list
    if not nothing_left and bought.status != CardLineState.DISPUTED:
        moves += _to(bought, _state_of(ctx.db, bought))

    def booking() -> None:
        for row, lines in entries:
            if lines:
                the_ledger().book(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    owner=OWNER,
                    kind="card_refund",
                    document_id=row.id,
                    entry=Entry(
                        day=day, currency=back.booked_currency, lines=tuple(lines)
                    ),
                    actor_id=ctx.actor_id,
                )
        if repaid is not None:
            repaid()

    _run(
        ctx.db,
        ctx.tenant_id,
        [steps.kept(card, MANAGE_RIGHT), *moves],
        then=booking,
    )


def _repaid_by_card(
    ctx: ListContext,
    back: CardLine,
    advance_id: UUID,
    amount: Decimal,
    day: date,
) -> tuple[CashAdvance, Callable[[], None], UUID]:
    """Money back on the card kept as the holder paying private spending: the
    use, and the entry to make for it."""
    advance = money._advance(ctx, advance_id)
    if (
        advance.kind != AdvanceKind.PRIVATE_CARD.value
        or advance.person_party_id != back.holder_party_id
    ):
        raise InvalidCommand("choose private spending of this card's holder")
    if money._person(ctx) == advance.person_party_id:
        raise NotPermitted("someone else records your own repayment")
    if amount > money.advance_left(ctx.db, ctx.tenant_id, advance):
        raise InvalidCommand("more than is still owed of it")
    use = AdvanceUse(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        advance_id=advance.id,
        amount=amount,
        used_on=day,
        reference=f"card line {back.day} {back.reference}"[:160],
        recorded_by=ctx.actor_id,
        card_line_id=back.id,
    )
    ctx.db.add(use)
    ctx.db.flush()
    waiting = back.waiting_account_id
    books = waiting is not None and ledger_if_any() is not None
    advances = (
        account_of(ctx.db, ctx.tenant_id, money.ADVANCE_ACCOUNT) if books else None
    )

    def booking() -> None:
        if books:
            assert waiting is not None and advances is not None
            _move(ctx, "advance_repayment", use.id, day, waiting, advances, amount)

    return advance, booking, use.id


def repayment(ctx: ListContext, line_id: UUID, advance_id: UUID) -> None:
    """Money back on the card that is the holder paying private spending."""
    back = _money_back(ctx, line_id)
    _require_booked(back)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    advance, booking, _ = _repaid_by_card(
        ctx, back, advance_id, back.booked_amount, day
    )
    _run(ctx.db, ctx.tenant_id, _to(back, CardLineState.MATCHED.value))
    back.matched_line_id = advance.card_line_id
    back.cleared_on = day
    money._settled_or_not(ctx, advance, then=booking)


def refunded(db: Session, claim: ExpenseClaim) -> bool:
    """A line of this claim has been given back by the card."""
    return (
        db.scalar(
            select(CardRefund.id)
            .where(
                CardRefund.tenant_id == claim.tenant_id,
                CardRefund.claim_line_id.in_([x.id for x in claim.lines]),
                CardRefund.undone_on.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def not_a_refund(ctx: ListContext, line_id: UUID) -> None:
    """A purchase and its money back were matched by mistake: the books entries
    are counter-booked today, the tax taken back counts again, a repayment made
    with it is taken back, both lines wait."""
    money._allowed(ctx, MANAGE_RIGHT)
    one = _line(ctx.db, ctx.tenant_id, line_id)
    found = ctx.db.scalars(
        select(CardRefund)
        .where(
            CardRefund.tenant_id == ctx.tenant_id,
            or_(CardRefund.back_line_id == one.id, CardRefund.bought_line_id == one.id),
            CardRefund.undone_on.is_(None),
        )
        .with_for_update()
    ).all()
    if not found:
        raise InvalidLifecycle("only a purchase and its refund")
    if len({row.back_line_id for row in found}) > 1:
        raise InvalidLifecycle("several refunds: open the money-back line")
    back = _line(ctx.db, ctx.tenant_id, found[0].back_line_id)
    bought = _line(ctx.db, ctx.tenant_id, found[0].bought_line_id)
    card = _card(ctx.db, ctx.tenant_id, one.card_id)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    for row in found:
        row.undone_on = day
    ctx.db.flush()
    for row in found:
        if row.claim_line_id is not None:
            item = ctx.db.get(ExpenseClaimLine, row.claim_line_id)
            put_back_tax_line(
                ctx.db, ctx.tenant_id, item, day, ctx.now, f"refund:{row.id}"
            )
    moves: list[steps.Step] = []
    entries: list[Callable[[], None]] = []
    use_id = ctx.db.scalar(
        select(AdvanceUse.id).where(
            AdvanceUse.tenant_id == ctx.tenant_id,
            AdvanceUse.card_line_id == back.id,
            AdvanceUse.undone_on.is_(None),
        )
    )
    if use_id is not None:  # taking it back puts the money-back line to explain
        money._undo_use(ctx, use_id, "not a refund", day, moves, entries)
    else:
        moves += _to(back, CardLineState.TO_EXPLAIN.value)
        back.matched_line_id = None
        back.cleared_on = None
    # a disputed purchase stays disputed
    if bought.status != CardLineState.DISPUTED:
        moves += _to(bought, _waits_as(ctx.db, bought))
    if bought.status == CardLineState.MATCHED:
        bought.matched_line_id = None
        bought.cleared_on = None

    def booking() -> None:
        for row in found:
            if row.booked:
                money._unbook(ctx, "card_refund", row.id, day, "not a refund")
        for entry in entries:
            entry()

    _run(
        ctx.db,
        ctx.tenant_id,
        [steps.kept(card, MANAGE_RIGHT), *moves],
        then=booking,
    )


def _waits_as(db: Session, bought: CardLine) -> str:
    """Where a purchase stands once a refund of it is undone."""
    if bought.status != CardLineState.MATCHED:
        return _state_of(db, bought)
    private = _private(db, bought)
    free = bought.booked_amount - _claimed(db, bought)
    if private is not None:
        free -= private.approved_amount or private.amount
    free -= sum(
        (
            _share_of(x, bought)
            for x in _refunds_of(db, bought)
            if x.claim_line_id is None
        ),
        Decimal(0),
    )
    if free > 0:
        return CardLineState.TO_EXPLAIN.value
    if _claim_lines(db, bought):
        return CardLineState.IN_CLAIM.value
    return CardLineState.PRIVATE.value


def not_of_this_card(ctx: ListContext, line_id: UUID, reason: str) -> None:
    """A bank line brought to the wrong card: counter-booked, its match taken
    back and note withdrawn, and the bank line free for the right one."""
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    why = _typed(reason)
    if (
        line.status != CardLineState.TO_EXPLAIN
        or line.claim_line_id is not None
        or _private(ctx.db, line) is not None
    ):
        raise InvalidLifecycle("only a line that is not explained")
    if not line.source.startswith("bank:"):
        raise InvalidLifecycle("only a line brought in from the bank account")
    _not_opening(line)
    _not_refunded(ctx.db, line)
    feed = card_feed.giver()
    if feed is None:
        raise InvalidLifecycle("the link with banking is not installed")
    card = _card(ctx.db, ctx.tenant_id, line.card_id)
    bank_line_id = UUID(line.source.removeprefix("bank:"))
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    books = line.booked_day is not None and ledger_if_any() is not None
    moves = _to(line, CardLineState.REMOVED.value)
    line.source = f"not:{line.id}"  # the bank line can be brought in again
    line.cleared_on = day
    line.note = f"Not of this card: {why}"[:500]

    def booking() -> None:
        if books:
            _unbook_line(ctx, line, day, why)

    feed.let_go(
        ctx,
        line.id,
        bank_line_id,
        why,
        [steps.kept(card, MANAGE_RIGHT), *moves],
        booking,
    )


def our_payment(ctx: ListContext, line_id: UUID, reference: str) -> None:
    """The statement shows our own payment to the card company. It is booked
    where it was paid from, so this line's entry is counter-booked."""
    line = _money_back(ctx, line_id)
    why = _typed(reference)
    _not_opening(line)
    if line.source.startswith("bank:"):
        raise InvalidLifecycle("a bank line is matched in banking")
    card = _card(ctx.db, ctx.tenant_id, line.card_id)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    books = line.booked_day is not None and ledger_if_any() is not None
    line.cleared_on = day
    line.note = f"Our payment to the card company: {why}"[:500]

    def booking() -> None:
        if books:
            _unbook_line(ctx, line, day, why)

    _run(
        ctx.db,
        ctx.tenant_id,
        [steps.kept(card, MANAGE_RIGHT), *_to(line, CardLineState.MATCHED.value)],
        then=booking,
    )


def reopen_repayment(db: Session, tenant_id: UUID, line_id: UUID) -> list[steps.Step]:
    """A repayment taken back: its money waits to be explained again."""
    line = _line(db, tenant_id, line_id)
    if line.status != CardLineState.MATCHED:
        return []
    if db.scalar(
        select(CardRefund.id)
        .where(
            CardRefund.tenant_id == tenant_id,
            CardRefund.back_line_id == line.id,
            CardRefund.undone_on.is_(None),
        )
        .limit(1)
    ):
        raise InvalidLifecycle(
            "this money back is matched as a refund: say 'Not a refund after all' "
            "on the card line"
        )
    line.matched_line_id = None
    line.cleared_on = None
    return _to(line, CardLineState.TO_EXPLAIN.value)


def dispute(ctx: ListContext, line_id: UUID, reason: str) -> None:
    """The line stays on the waiting account and is listed apart."""
    line = _line(ctx.db, ctx.tenant_id, line_id)
    _theirs_or_manager(ctx, line)
    if line.status != CardLineState.TO_EXPLAIN:
        raise InvalidLifecycle("only a line that is not explained")
    line.note = f"Disputed: {_typed(reason)}"[:500]
    _run(ctx.db, ctx.tenant_id, _to(line, CardLineState.DISPUTED.value, "dispute"))


def dispute_over(ctx: ListContext, line_id: UUID) -> None:
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    if line.status != CardLineState.DISPUTED:
        raise InvalidLifecycle("this line is not disputed")
    _run(ctx.db, ctx.tenant_id, _to(line, _state_of(ctx.db, line), "dispute"))


def mark_double(ctx: ListContext, line_id: UUID, of_line_id: UUID, reason: str) -> None:
    """The same money taken in twice: this one's entry is counter-booked."""
    money._allowed(ctx, MANAGE_RIGHT)
    line = _line(ctx.db, ctx.tenant_id, line_id)
    why = _typed(reason)
    if line.status != CardLineState.TO_EXPLAIN or _private(ctx.db, line) is not None:
        raise InvalidLifecycle("only a line that is not explained")
    if line.source.startswith("bank:"):
        raise InvalidLifecycle("a bank line is marked double in banking")
    if line.claim_line_id is not None:
        raise InvalidLifecycle("only a line that is not explained")
    _not_opening(line)
    _not_refunded(ctx.db, line)
    first = _line(ctx.db, ctx.tenant_id, of_line_id)
    if (
        first.id == line.id
        or first.status == CardLineState.DOUBLE
        or (first.card_id, first.day, first.direction, first.amount)
        != (line.card_id, line.day, line.direction, line.amount)
    ):
        raise InvalidCommand(
            "name the line it doubles: same card, day, amount and direction"
        )
    actor = money._person(ctx)
    if actor in (line.holder_party_id, first.holder_party_id):
        raise NotPermitted("someone else says your own line was taken in twice")
    line.matched_line_id = first.id
    card = _card(ctx.db, ctx.tenant_id, line.card_id)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    books = line.booked_day is not None and ledger_if_any() is not None
    line.cleared_on = day
    line.note = f"Taken in twice: {why}"[:500]

    def booking() -> None:
        if books:
            _unbook_line(ctx, line, day, why)

    _run(
        ctx.db,
        ctx.tenant_id,
        [steps.kept(card, MANAGE_RIGHT), *_to(line, CardLineState.DOUBLE.value)],
        then=booking,
    )
