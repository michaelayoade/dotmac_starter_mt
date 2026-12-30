"""An expense claim approved in another application, to be paid here (D-1364).

What is sent is kept as received. A job makes one claim of our own from it, in
the claimant's name, and hands it in: from there limits, receipt rules, tax,
booking and paying are those of every claim. The approval there counts as the
first of two; one vote here is always needed. Only approvers change such a claim,
and once refused it is over here: it is claimed again where it was made.

What stands is answered back, written only when a fact changes. Silence is never
a release: what may have been paid before a restore waits for a person.

One lock order: the received claim, then expenses' claims.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, NamedTuple
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from dotmac_approvals import (
    ApprovalError,
    KernelPeople,
    RunState,
    expire_run,
    lock_run,
)
from dotmac_files import StoredFileNotFound, get_file
from dotmac_kernel.audit_record import running_job, write_fields
from dotmac_kernel.booking import account_name
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.models import Party
from dotmac_kernel.person_now import holders
from dotmac_kernel.rates import day_rate
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_kind import action
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import claim_ground, claim_port, claim_sending, second, steps
from dotmac_expenses.claim_records import (
    ClaimAnswerShare,
    ClaimCategoryMatch,
    ClaimReceived,
    ClaimReceiving,
    ReceivedState,
)
from dotmac_expenses.contracts import (
    ClaimInputVat,
    ClaimLineDraft,
    ClaimStatus,
    CreateClaim,
    ExpensesError,
    InvalidLifecycle,
    PolicyContext,
)
from dotmac_expenses.models import (
    CashAdvance,
    ClaimLiability,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
    PaidBy,
    PayeeAccount,
)
from dotmac_expenses.money_settings import CLAIM_VAT

logger = logging.getLogger(__name__)

#: The list of this application's answers, and the key scope that reads it.
RESOURCE: Final = "claim_answers"
READ_SCOPE: Final = "expenses.claim_answer.share"
#: The list claims are read from, and the record their receipts hang on until
#: the claim is made.
SOURCE: Final = "claims_to_pay"
RECEIVED_TYPE: Final = "expenses.claim_received"
LINE_TYPE: Final = "expenses.claim_line"
MATCH_RIGHT: Final = "expenses.claim_received.match"
COMPARE_RIGHT: Final = "expenses.claim_received.compare"
#: The point people fill: ``party_of(db, tenant_id, staff_id)``.
STAFF_POINT: Final = "expenses.staff"
_CENT: Final = Decimal("0.01")

NOT_STAFF: Final = "The claimant is not among our staff here."
AFTER_LEFT: Final = "A line is dated after their last day: is it right?"
NO_FILES: Final = "Its receipts have not arrived yet."
BAD_FILE: Final = "A receipt was not accepted: refuse the claim so it is made again."
NOT_SENT: Final = "Receipts not sent"
REFUSED_HERE: Final = "Receipts refused here"
ON_ITS_WAY: Final = "Receipts on their way"
BEING_ADDED: Final = "Receipts being added"
NEEDS_SENT: Final = (
    "Its receipts were not sent and a category needs one: check that the other "
    "application's key may read files."
)
USED_TWICE: Final = "A receipt that arrived is already used on another claim"
TOO_LATE: Final = "A receipt arrived after the approval and is not on the claim."
GIVEN_BACK: Final = "Its receipts arrived: decide it again."
LINES_CHANGED: Final = (
    "Its lines changed here: the receipts that arrived are not added."
)
ENDED: Final = "They ended it there: refuse it."
PAID_THERE: Final = "It was paid already: approve it and record that payment by hand."


SAY_WHERE: Final = "Say where it is to be paid: open your claim there."


def payee_named(db: Session, tenant_id: UUID, claim_id: UUID) -> bool:
    """All three of bank, name and number are given for this claim."""
    row = db.scalar(
        select(PayeeAccount).where(
            PayeeAccount.tenant_id == tenant_id, PayeeAccount.document_id == claim_id
        )
    )
    return row is not None and bool(
        row.bank_code and row.account_name and row.account_secret_sealed
    )


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"expenses.claim_received.{name}", said)


_NOT_WAITING: Final = _words("not_waiting", "It is not waiting")


def _cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


# ------------------------------------------------------------- who and what


def party_of(db: Session, tenant_id: UUID, staff_id: str) -> UUID | None:
    """Whom our own staff id names, where staff records say."""
    try:
        road = partner(STAFF_POINT)
    except ContributionError:
        return None
    if road is None:
        return None
    found: UUID | None = road.party_of(db, tenant_id, staff_id)
    return found


def of_claim(db: Session, tenant_id: UUID, claim_id: UUID) -> ClaimReceived | None:
    return db.scalar(
        select(ClaimReceived).where(
            ClaimReceived.tenant_id == tenant_id, ClaimReceived.claim_id == claim_id
        )
    )


def closed_to_people(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why nobody changes, cancels or reopens this claim here, else ""."""
    row = of_claim(db, tenant_id, claim_id)
    return "" if row is None else f"Claim it again in {row.application}."


def why_ended(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why nothing approves, books or pays it, else ""."""
    row = of_claim(db, tenant_id, claim_id)
    return ENDED if row is not None and row.ended_there == "refused" else ""


def why_paid_there(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why it is not refused and no money goes out for it again, else ""."""
    row = of_claim(db, tenant_id, claim_id)
    return PAID_THERE if row is not None and row.ended_there == "paid" else ""


# ------------------------------------------------- paid twice (D-1925)

PAID_TWICE: Final = "Paid twice"
PAID_HERE: Final = "Paid here already"
TAKE_BACK_FIRST: Final = "Take back what was set off here first."
#: Who records it may: who records any payment.
_PAY_RIGHT: Final = "expenses.payments.record"


def debt_id(received_id: UUID) -> UUID:
    """The one advance a received claim can ever make, so it is made once."""
    return uuid5(NAMESPACE_URL, f"expenses.paid_twice:{received_id}")


def _money_gone(db: Session, claim: ExpenseClaim) -> str:
    """Whether the money of another claim went out: "full", "part" (set off in
    part against an advance) or ""."""
    if claim.status != ClaimStatus.APPROVED:
        return ""
    if claim.paid_by == PaidBy.COMPANY_CARD.value:
        return "full"
    owed = db.scalar(
        select(ClaimLiability).where(
            ClaimLiability.tenant_id == claim.tenant_id,
            ClaimLiability.claim_id == claim.id,
        )
    )
    if owed is None or owed.amount_settled <= 0:
        return ""
    return "full" if owed.status == "settled" else "part"


def paid_twice(
    db: Session, tenant_id: UUID, claim_id: UUID
) -> list[tuple[int, ExpenseClaimLine, bool]]:
    """``(number, our line, only set off in part)`` of each line of a claim
    paid there whose receipt stands on a line of another claim of the same
    person whose money went out here."""
    row = of_claim(db, tenant_id, claim_id)
    claim = db.get(ExpenseClaim, claim_id)
    if row is None or claim is None or row.ended_there != "paid":
        return []
    lines = sorted(claim.lines, key=lambda x: x.sequence)
    if len(lines) != len(row.lines):
        raise InvalidLifecycle(LINES_CHANGED)
    found = []
    for number, (line, sent) in enumerate(zip(lines, row.lines, strict=True), 1):
        hashes = []
        for theirs in sent.get("files") or ():
            if not (taken := row.files_taken.get(str(theirs))):
                continue
            try:
                stored = get_file(db, scope=TenantScope(tenant_id), file_id=UUID(taken))
            except StoredFileNotFound:
                continue
            hashes.append(stored.checksum_sha256.removeprefix("sha256:"))
        if not hashes:
            continue
        from dotmac_expenses.service import told_apart  # imports this

        others = db.execute(
            select(ExpenseClaim, ExpenseReceipt.sha256)
            .join(
                ExpenseClaimLine,
                (ExpenseClaimLine.tenant_id == ExpenseClaim.tenant_id)
                & (ExpenseClaimLine.claim_id == ExpenseClaim.id),
            )
            .join(
                ExpenseReceipt,
                (ExpenseReceipt.tenant_id == ExpenseClaimLine.tenant_id)
                & (ExpenseReceipt.claim_line_id == ExpenseClaimLine.id),
            )
            .where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.id != claim_id,
                ExpenseClaim.claimant_party_id == claim.claimant_party_id,
                ExpenseReceipt.sha256.in_(hashes),
            )
        ).all()
        gone = {
            _money_gone(db, other)
            for other, sha256 in others
            if other.id not in told_apart(db, tenant_id, claim_id, sha256)
        } - {""}
        if gone:
            found.append((number, line, "part" in gone))
    return found


def why_double(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why nothing approves it: a line paid here already is allowed something."""
    found = paid_twice(db, tenant_id, claim_id)
    if any(part for _, _, part in found):
        return TAKE_BACK_FIRST
    numbers = [
        str(number)
        for number, line, _ in found
        if (
            line.claimed_amount
            if line.approved_amount is None
            else line.approved_amount
        )
        > 0
    ]
    if not numbers:
        return ""
    said = f"{PAID_HERE}: lower line {' and '.join(numbers)} to nothing"
    claim = db.get(ExpenseClaim, claim_id)
    if claim is not None and len(found) == len(claim.lines):
        said += ", or reject the claim"  # rejecting is open only then
    return said + "."


def all_double(db: Session, tenant_id: UUID, claim_id: UUID) -> bool:
    """Every line was paid here in full: the one paid there may be rejected."""
    found = paid_twice(db, tenant_id, claim_id)
    claim = db.get(ExpenseClaim, claim_id)
    return (
        claim is not None
        and bool(found)
        and len(found) == len(claim.lines)
        and not any(part for _, _, part in found)
    )


def unrecorded(db: Session, row: ClaimReceived, claim: ExpenseClaim) -> Decimal:
    """What was paid there above what is approved here: of an approved claim,
    what the books still hold of it; of any other, nothing is approved."""
    approved = Decimal(0)
    if claim.status == ClaimStatus.APPROVED:
        approved = _money(db, claim)[3]
    return row.total - approved


def left_over(
    db: Session, row: ClaimReceived, claim: ExpenseClaim, debt: CashAdvance
) -> str:
    """What a debt that stands leaves unrecorded, said; "" where nothing."""
    left = unrecorded(db, row, claim) - debt.amount
    if left <= 0:
        return ""
    return (
        f"{PAID_TWICE}: {left:.2f} is not recorded yet: take back "
        f"{debt.reference} first, then record it whole"
    )


def note_unrecorded(db: Session, tenant_id: UUID, claim_id: UUID | None) -> None:
    """Said on the received claim until it is recorded. Nothing is answered."""
    if claim_id is None:
        return
    compare(db, tenant_id, claim_id)  # asked at the approval and its taking back
    row = of_claim(db, tenant_id, claim_id)
    claim = db.get(ExpenseClaim, claim_id)
    if row is None or claim is None or row.ended_there != "paid":
        return
    if claim.status not in (
        ClaimStatus.APPROVED,
        ClaimStatus.REJECTED,
        ClaimStatus.APPROVAL_WITHDRAWN,
    ):
        return
    debt = db.get(CashAdvance, debt_id(row.id))
    if debt is not None and debt.status != "cancelled":
        row.waits = left_over(db, row, claim, debt) or None
    else:
        left = unrecorded(db, row, claim)
        row.waits = (
            f"{PAID_TWICE}: {left:.2f} is not recorded yet" if left > 0 else None
        )
    db.flush()


def lock_paid_there(
    db: Session, tenant_id: UUID, received_id: UUID
) -> ClaimReceived | None:
    """The received claim paid there, locked: before any claim or advance."""
    return db.scalar(
        select(ClaimReceived)
        .where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.id == received_id,
            ClaimReceived.ended_there == "paid",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def lock_of_debt(
    db: Session, tenant_id: UUID, advance_id: UUID
) -> ClaimReceived | None:
    """The received claim whose debt this advance is, locked; else None."""
    for received_id in db.scalars(
        select(ClaimReceived.id).where(
            ClaimReceived.tenant_id == tenant_id, ClaimReceived.ended_there == "paid"
        )
    ):
        if debt_id(received_id) == advance_id:
            return lock_paid_there(db, tenant_id, received_id)
    return None


def _said_paid_above(values: Mapping[str, Any]) -> tuple[UUID, date]:
    try:
        return (
            UUID(str(values.get("pay_from") or "")),
            date.fromisoformat(str(values.get("payment_date") or "")),
        )
    except ValueError:
        raise SaidRefusal("Say the account and the day paid.") from None


def paid_above(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The press: what was paid there above what is approved is owed back."""
    from dotmac_expenses import money  # money imports this

    account, day = _said_paid_above(values)
    money.record_paid_above(
        ctx,
        record_id,
        from_account_id=account,
        day=day,
        reference=str(values.get("payment_reference") or "").strip(),
        bank_account=str(values.get("bank_account") or ""),
    )


def _paid_above_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """Who will owe how much, and the entry, before anything is written."""
    from dotmac_expenses import money  # money imports this

    account, day = _said_paid_above(values)
    _, row, claim, _, owed, paid_from = money.paid_above_facts(
        ctx, UUID(str(record_id)), account
    )
    person = ctx.db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id == claim.claimant_party_id
        )
    )
    advances = money.account_of(ctx.db, ctx.tenant_id, money.ADVANCE_ACCOUNT)
    advances_name = (
        account_name(ctx.db, ctx.tenant_id, str(advances))
        or money.ADVANCE_ACCOUNT.label
    )

    def said(amount: Decimal) -> str:
        return f"{row.currency_code} {amount:,.2f}"

    return Worked(
        columns=("", ""),
        rows=(
            ("Owes it back", person or ""),
            ("Claim", f"{row.number} from {row.application}"),
            ("Paid there", said(row.total)),
            ("Approved here", said(row.total - owed)),
            ("Owed back", said(owed)),
            ("Paid on", day.isoformat()),
            ("Booked", f"Dr {advances_name}, Cr {paid_from}"),
        ),
    )


def _paid_there(record: Mapping[str, Any]) -> bool:
    return _standing(record) == "handed_in" and record.get("ended_there") == "paid"


def _cash_options(ctx: ListContext) -> list[tuple[str, str]]:
    from dotmac_expenses.choices import cash_accounts

    return [(x.value, x.label) for x in cash_accounts(ctx, UUID(int=0))]


def _bank_options(ctx: ListContext) -> list[tuple[str, str]]:
    from dotmac_expenses.choices import bank_accounts

    return [(x.value, x.label) for x in bank_accounts(ctx, UUID(int=0))]


def _per_line(row: ClaimReceived, said: str, of: Callable[[str], bool]) -> str:
    """``said`` and, line by line, how many named receipts ``of`` picks."""
    found = []
    for number, line in enumerate(row.lines, start=1):
        count = sum(1 for x in line.get("files") or () if of(str(x)))
        if count:
            found.append(f"line {number} ({line['words']}, {line['amount']}): {count}")
    return f"{said}: {'; '.join(found)}" if found else ""


def not_sent(row: ClaimReceived) -> str:
    """The receipts its lines name that the sender's list leaves out and that
    have not been taken, so they never come by themselves, else ""."""
    named = set(row.files_named)
    return _per_line(
        row, NOT_SENT, lambda x: x not in named and not row.files_taken.get(x)
    )[:300]


def not_sent_of(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """For the one who is to vote on the claim made of it: every receipt its
    lines name that is not on the claim."""
    row = of_claim(db, tenant_id, claim_id)
    if row is None:
        return ""
    named = set(row.files_named)
    said = [
        not_sent(row),
        _per_line(row, REFUSED_HERE, lambda x: row.files_taken.get(x) == ""),
        _per_line(row, ON_ITS_WAY, lambda x: x in named and x not in row.files_taken),
    ]
    if row.ended_there == "paid" and _stands_on_a_claim_here(db, row):
        said.insert(0, f"{USED_TWICE}: compare")
    claim = db.get(ExpenseClaim, claim_id)
    if claim is not None:
        try:
            late = {file_id for _, file_id in _not_on_claim(db, row, claim)}
        except InvalidLifecycle as changed:
            said.append(str(changed))
        else:
            said.append(
                _per_line(
                    row,
                    BEING_ADDED,
                    lambda x: (
                        bool(taken := row.files_taken.get(x)) and UUID(taken) in late
                    ),
                )
            )
    return ". ".join(x for x in said if x)[:300]


def _not_on_claim(
    db: Session, row: ClaimReceived, claim: ExpenseClaim
) -> list[tuple[ExpenseClaimLine, UUID]]:
    """``(line, our file)`` of each receipt that has arrived and is on no line
    of the claim."""
    wanted = [
        (place, UUID(taken))
        for place, sent in enumerate(row.lines)
        for theirs in sent.get("files") or ()
        if (taken := row.files_taken.get(str(theirs)))
    ]
    if not wanted:
        return []
    on = set(
        db.scalars(
            select(ExpenseReceipt.file_id)
            .join(
                ExpenseClaimLine,
                (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
                & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
            )
            .where(
                ExpenseReceipt.tenant_id == row.tenant_id,
                ExpenseClaimLine.claim_id == claim.id,
            )
        )
    )
    wanted = [x for x in wanted if x[1] not in on]
    if not wanted:
        return []
    lines = sorted(claim.lines, key=lambda x: x.sequence)
    if len(lines) != len(row.lines):
        raise InvalidLifecycle(LINES_CHANGED)
    return [(lines[place], file_id) for place, file_id in wanted]


def _used_elsewhere(
    db: Session, claim: ExpenseClaim, late: list[tuple[ExpenseClaimLine, UUID]]
) -> bool:
    from dotmac_expenses.service import receipt_used_on  # imports this

    scope = TenantScope(claim.tenant_id)
    for line, file_id in late:
        stored = get_file(db, scope=scope, file_id=file_id)
        sha256 = stored.checksum_sha256.removeprefix("sha256:")
        if receipt_used_on(
            db, claim.tenant_id, line.id, claim.id, sha256, received=True
        ):
            return True
    return False


def why_receipt_twice(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why nothing approves it: a receipt that arrived after it was handed in
    stands on another claim too, else "". For a claim typed here: a receipt on
    its lines that a sent claim holds on no line of its own (D-1900)."""
    claim = db.get(ExpenseClaim, claim_id)
    if claim is None:
        return ""
    row = of_claim(db, tenant_id, claim_id)
    if row is None:
        twice = _held_by_a_sent_claim(db, claim)
    elif row.ended_there == "paid":
        return ""  # the money left there: approving and paying only record it
    else:
        try:
            late = _not_on_claim(db, row, claim)
        except InvalidLifecycle:
            # its lines were changed here: held all the same (D-1969)
            twice = bool(_same_receipts(db, row, claim))
        else:
            twice = bool(late) and _used_elsewhere(db, claim, late)
        # its own receipt on its line, which another claim holds on none (A1)
        twice = twice or _held_by_a_sent_claim(db, claim)
    return f"{USED_TWICE}: reject this one, or that one." if twice else ""


def why_not_paid_twice(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why no money goes out for it: the question of the approval, asked again,
    since "It was paid" or a receipt may come after it (D-1900)."""
    if not why_receipt_twice(db, tenant_id, claim_id):
        return ""
    return f"{USED_TWICE}: take back this one's approval, or that one's."


def _held_by_a_sent_claim(db: Session, claim: ExpenseClaim) -> bool:
    from dotmac_expenses.service import _on_a_sent_claim  # imports this

    hashes = db.scalars(
        select(ExpenseReceipt.sha256)
        .join(
            ExpenseClaimLine,
            (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
            & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
        )
        .where(
            ExpenseReceipt.tenant_id == claim.tenant_id,
            ExpenseClaimLine.claim_id == claim.id,
        )
    ).all()
    return any(
        _on_a_sent_claim(db, claim.tenant_id, claim.id, x) is not None for x in hashes
    )


def _stands_on_a_claim_here(db: Session, row: ClaimReceived) -> list[UUID]:
    """The other claims that stand and have a line with a receipt that arrived
    for this one."""
    hashes = []
    for taken in row.files_taken.values():
        if not taken:
            continue
        try:
            stored = get_file(db, scope=TenantScope(row.tenant_id), file_id=UUID(taken))
        except StoredFileNotFound:
            continue
        hashes.append(stored.checksum_sha256.removeprefix("sha256:"))
    if not hashes:
        return []
    from dotmac_expenses.service import told_apart  # imports this

    own = row.claim_id or row.id
    apart = {x for h in hashes for x in told_apart(db, row.tenant_id, own, h)}
    query = (
        select(ExpenseClaim.id)
        .select_from(ExpenseReceipt)
        .join(
            ExpenseClaimLine,
            (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
            & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
        )
        .join(
            ExpenseClaim,
            (ExpenseClaim.tenant_id == ExpenseClaimLine.tenant_id)
            & (ExpenseClaim.id == ExpenseClaimLine.claim_id),
        )
        .where(
            ExpenseReceipt.tenant_id == row.tenant_id,
            ExpenseReceipt.sha256.in_(hashes),
            ExpenseClaim.id.not_in(apart),
            ExpenseClaim.status.not_in(
                (
                    ClaimStatus.CANCELLED,
                    ClaimStatus.REJECTED,
                    ClaimStatus.APPROVAL_WITHDRAWN,
                )
            ),
        )
        .distinct()
    )
    if row.claim_id is not None:
        query = query.where(ExpenseClaim.id != row.claim_id)
    return list(db.scalars(query))


# ---------------------------------- the same receipt after the approval (D-1969)


class SameReceipt(NamedTuple):
    """Another claim holding a receipt that is on no line of the received one."""

    number: str
    gone: str  # "paid", "part paid" or "not paid"
    claimant: UUID | None
    run_id: UUID | None
    claim_id: UUID | None


#: False where it could not be told: asked again at the next run.
SameTeller = Callable[
    [Session, ClaimReceived, ExpenseClaim | None, list[SameReceipt], list[str]], bool
]
_SAME_TOLD: list[SameTeller] = []


def use_same_receipt_notice(tell: SameTeller) -> None:
    if tell not in _SAME_TOLD:
        _SAME_TOLD.append(tell)


def _late_content(
    db: Session, row: ClaimReceived, claim: ExpenseClaim | None
) -> list[str]:
    """The content of each receipt that arrived and is on no line of its claim."""
    on: set[UUID] = set()
    if claim is not None:
        on = set(
            db.scalars(
                select(ExpenseReceipt.file_id)
                .join(
                    ExpenseClaimLine,
                    (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
                    & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
                )
                .where(
                    ExpenseReceipt.tenant_id == row.tenant_id,
                    ExpenseClaimLine.claim_id == claim.id,
                )
            )
        )
    found = set()
    for taken in row.files_taken.values():
        if not taken or UUID(taken) in on:
            continue
        try:
            stored = get_file(db, scope=TenantScope(row.tenant_id), file_id=UUID(taken))
        except StoredFileNotFound:
            continue
        found.add(stored.checksum_sha256.removeprefix("sha256:"))
    return sorted(found)


def _gone(db: Session, tenant_id: UUID, claim: ExpenseClaim) -> str:
    """Whether its money went out: here, there, or where it was sent to."""
    received = of_claim(db, tenant_id, claim.id)
    if received is not None and received.ended_there == "paid":
        return "paid"
    if how := _money_gone(db, claim):
        return "paid" if how == "full" else "part paid"
    away = claim_sending.sent(db, tenant_id, claim.id)
    if away is not None and away.answer in ("paid", "part_paid"):
        return "paid" if away.answer == "paid" else "part paid"
    return "not paid"


def _same_receipts(
    db: Session,
    row: ClaimReceived,
    claim: ExpenseClaim | None,
    *,
    wait: bool = False,
) -> dict[str, SameReceipt]:
    """``claim:sha256`` to the other claim, for each pair."""
    from dotmac_expenses.service import (  # imports this
        claims_with_receipt,
        wait_on_content,
    )

    found: dict[str, SameReceipt] = {}
    for sha256 in _late_content(db, row, claim):  # sorted: locked in one order
        if wait:  # one kept at this moment on another claim is saved first
            wait_on_content(db, row.tenant_id, sha256)
        claims, rows = claims_with_receipt(db, row.tenant_id, row, sha256)
        for other in claims:
            theirs = of_claim(db, row.tenant_id, other.id)
            found[f"{other.id}:{sha256}"] = SameReceipt(
                other.reference
                if theirs is None
                else f"{theirs.number} from {theirs.application}",
                _gone(db, row.tenant_id, other),
                other.claimant_party_id,
                other.approval_run_id,
                other.id,
            )
        for held in rows:
            made = (
                None if held.claim_id is None else db.get(ExpenseClaim, held.claim_id)
            )
            found.setdefault(
                f"{held.claim_id or held.id}:{sha256}",
                SameReceipt(
                    f"{held.number} from {held.application}",
                    "paid" if made is None else _gone(db, row.tenant_id, made),
                    held.claimant_party or party_of(db, row.tenant_id, held.claimant),
                    None if made is None else made.approval_run_id,
                    held.claim_id,
                ),
            )
    return found


def _shown_name(
    db: Session, row: ClaimReceived, claim: ExpenseClaim | None, other: SameReceipt
) -> str:
    """Its number on the received list only as D-1884 allows: the claimant's own
    and every reader of the list may read claims. The notice names it."""
    from dotmac_expenses.service import may_list_number  # imports this

    mine = row.claimant_party if claim is None else claim.claimant_party_id
    if other.claimant != mine or not may_list_number(db, row.tenant_id):
        return "another claim"
    return other.number


def _same_words(
    db: Session,
    row: ClaimReceived,
    claim: ExpenseClaim | None,
    found: dict[str, SameReceipt],
) -> str:
    names = ", ".join(
        dict.fromkeys(
            f"{_shown_name(db, row, claim, x)} ({x.gone})" for x in found.values()
        )
    )
    other_gone = any(x.gone != "not paid" for x in found.values())
    mine_gone = claim is None or bool(_money_gone(db, claim))
    if other_gone and row.ended_there == "paid":
        way = (
            "Paid twice: take back any payment recorded here and this approval, "
            "then record what was paid there."
        )
    elif other_gone and mine_gone:
        way = (
            "Both are paid: once one is paid back, take back that payment, then "
            "its approval."
        )
    else:
        way = "What isn't paid waits: take one approval back, or say they differ."
    return f"Same receipt as {names}. {way}"[:300]


def _stays_approved(db: Session, claim: ExpenseClaim) -> bool:
    """Approved, and not written down to nothing: such a claim holds no receipt
    (D-2075), so it is not said to be held."""
    from dotmac_expenses.service import _written_down  # imports this

    return claim.status == ClaimStatus.APPROVED and claim.id not in set(
        db.scalars(_written_down(claim.tenant_id))
    )


def compare_row(db: Session, row: ClaimReceived) -> None:
    """After the approval, or after "It was paid": the receipts on no line of
    the claim against every other claim. Said once for each claim and receipt;
    nothing is paid, taken back or deducted by this."""
    if row.standing not in (ReceivedState.HANDED_IN, ReceivedState.PAID_BEFORE):
        return
    claim = None if row.claim_id is None else db.get(ExpenseClaim, row.claim_id)
    if claim is not None and claim.status in (ClaimStatus.DRAFT, ClaimStatus.SUBMITTED):
        return  # the approval's own question holds it
    after = row.standing == ReceivedState.PAID_BEFORE or (
        claim is not None and _stays_approved(db, claim)
    )
    has_files = any(row.files_taken.values())
    found = _same_receipts(db, row, claim, wait=True) if after and has_files else {}
    seen = row.same_receipt_seen
    new = [key for key in found if key not in (seen or {})]
    words = _same_words(db, row, claim, found) if found else None
    if row.same_receipt != words:
        row.same_receipt = words
    told = True
    if new:
        _noted(row, f"{USED_TWICE}: compare.")
        for key in new:
            # one sent away to be paid: the hold here does not reach it
            other = found[key].claim_id
            if other is None or found[key].gone == "paid":
                continue
            away = claim_sending.sent(db, row.tenant_id, other)
            if away is None or away.application in (row.note or ""):
                continue  # not sent, or "It was paid" said it already
            if away.answer == "part_paid":
                _noted(row, f"Ask {away.application} to stop the rest.")
            elif why := claim_sending.why_closed_here(db, row.tenant_id, other):
                _noted(row, why)
        others = [found[key] for key in new]
        answers = [tell(db, row, claim, others, new) for tell in _SAME_TOLD]
        told = False not in answers
    # marked as told only where it was: the match keeps the row with the job
    if seen is None or (new and told):
        marked = dict.fromkeys(new, "") if told else {}
        row.same_receipt_seen = {**(seen or {}), **marked}
    db.flush()


def compare(db: Session, tenant_id: UUID, claim_id: UUID) -> None:
    """From a road that holds the claim already: the received claim is locked
    before it everywhere else, so one in use is left to the job, not waited on."""
    row = db.scalar(
        select(ClaimReceived)
        .where(ClaimReceived.tenant_id == tenant_id, ClaimReceived.claim_id == claim_id)
        .with_for_update(skip_locked=True)
        # read before the lock by the road that asks: read it again
        .execution_options(populate_existing=True)
    )
    if row is not None:
        compare_row(db, row)


def _to_compare(db: Session, tenant_id: UUID) -> list[UUID]:
    """Never compared, or with a claim still named: whatever the answer says."""
    return list(
        db.scalars(
            select(ClaimReceived.id)
            .where(
                ClaimReceived.tenant_id == tenant_id,
                ClaimReceived.standing.in_(
                    (ReceivedState.HANDED_IN, ReceivedState.PAID_BEFORE)
                ),
                ClaimReceived.same_receipt_seen.is_(None)
                | ClaimReceived.same_receipt.is_not(None),
            )
            .order_by(ClaimReceived.application, ClaimReceived.other_id)
        )
    )


def _approver_there(db: Session, tenant_id: UUID, claim_id: UUID) -> UUID | None:
    row = of_claim(db, tenant_id, claim_id)
    return None if row is None else row.approver_there


second.use_approver_there(_approver_there)


def counted_approver(db: Session, row: ClaimReceived) -> UUID | None:
    """The approval there counts only if that person is linked, is not the
    claimant and worked here on the day they approved."""
    there = row.approved_by
    if there is None or there == row.claimant_party:
        return None
    day = company_day(db, row.tenant_id, row.approved_at)
    if _left_before(db, row.tenant_id, there, day):
        return None
    return there


def _left_before(db: Session, tenant_id: UUID, person: UUID, day: date) -> bool:
    """Had their last working day before ``day``."""
    from dotmac_expenses.cards import left_before  # it imports approval

    return person in (left_before(db, tenant_id, day) or ())


# ----------------------------------------------------------------- restores


def _watch(db: Session, tenant_id: UUID) -> ClaimReceiving:
    """The mark this database had when claims first came. A changed one means a
    restore: what was approved there before now may have been paid already."""
    road = claim_port.receiver()
    mark, stopped = (
        ("no link", False) if road is None else road.restore_state(db, tenant_id)
    )
    row = db.scalar(
        select(ClaimReceiving)
        .where(ClaimReceiving.tenant_id == tenant_id)
        .with_for_update()
    )
    if row is None:
        # not confirmed yet: a word no mark is, so that confirming it differs
        row = ClaimReceiving(
            id=uuid4(), tenant_id=tenant_id, mark="unconfirmed" if stopped else mark
        )
        db.add(row)
    elif not stopped and row.mark != mark:
        row.mark, row.since = mark, datetime.now(UTC)
    db.flush()
    return row


def stopped(db: Session, tenant_id: UUID) -> bool:
    road = claim_port.receiver()
    return road is None or road.restore_state(db, tenant_id)[1]


# ------------------------------------------------------------- taking a claim


def _matched(
    db: Session, tenant_id: UUID, application: str, lines: list[dict[str, Any]]
) -> None:
    """Every category they name has its row here, asked once; only its name
    follows theirs."""
    for theirs, name in {(x["category"], x["category_name"]) for x in lines}:
        row = db.scalar(
            select(ClaimCategoryMatch).where(
                ClaimCategoryMatch.tenant_id == tenant_id,
                ClaimCategoryMatch.application == application,
                ClaimCategoryMatch.other_id == theirs,
            )
        )
        if row is None:
            db.add(
                ClaimCategoryMatch(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    application=application,
                    other_id=theirs,
                    other_name=name[:160],
                )
            )
            db.flush()
        elif row.other_name != name[:160]:
            row.other_name = name[:160]


def take(db: Any, record: Any) -> ClaimReceived | None:
    """The flow's ``apply``."""
    said = record.payload
    if said.get("deleted"):
        return None
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("a claim names the application that sends it")
    sent = said["record"]
    tenant_id = record.tenant_id
    watch = _watch(db, tenant_id)
    row = db.scalar(
        select(ClaimReceived)
        .where(
            ClaimReceived.tenant_id == tenant_id,
            ClaimReceived.application == application,
            ClaimReceived.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    answered = sent.get("answered")
    approved_at = datetime.fromisoformat(sent["approved_at"])
    lines = list(sent["lines"])
    new = row is None
    if row is None:
        row = ClaimReceived(
            id=uuid4(),
            tenant_id=tenant_id,
            application=application,
            other_id=str(said["id"]),
            standing="waiting",
            files_taken={},
        )
        if answered is not None and answered != "refused":
            row.held = True
        elif watch.since is not None and approved_at < watch.since:
            row.held = True
    elif answered == "refused" and row.standing != ReceivedState.REFUSED:
        claim = None if row.claim_id is None else db.get(ExpenseClaim, row.claim_id)
        if claim is None and row.standing == ReceivedState.PAID_BEFORE:
            row.note = "They say it was refused: it was paid here, compare."
        elif claim is None:
            row.standing, row.why = ReceivedState.REFUSED, "They ended it there."
        elif claim.status not in (
            ClaimStatus.REJECTED,
            ClaimStatus.CANCELLED,
            ClaimStatus.APPROVAL_WITHDRAWN,
        ):
            row.ended_there = "refused"
    elif answered == "paid" and (sent.get("said_here") or not row.said_paid):
        # a person there said it was paid, or we were restored to before it was
        if row.standing == ReceivedState.WAITING:
            row.held = True
        elif row.standing == ReceivedState.HANDED_IN and not row.ended_there:
            row.ended_there, row.said_paid = "paid", False
            note_unrecorded(db, tenant_id, row.claim_id)  # it may be decided
    if new or row.standing == ReceivedState.WAITING:
        write_fields(
            ClaimReceived,
            row,
            {
                "number": str(sent["number"])[:80],
                "claimant": str(sent["claimant"]),
                "approver": str(sent["approver"]),
                "approved_at": approved_at,
                "purpose": str(sent["purpose"])[:500],
                "claim_day": date.fromisoformat(sent["day"]),
                "currency_code": str(sent["currency"]),
                "total": sum((Decimal(x["amount"]) for x in lines), Decimal(0)),
                "lines": lines,
            },
        )
        row.claimant_party = party_of(db, tenant_id, row.claimant)
        row.approved_by = party_of(db, tenant_id, row.approver)
    elif row.lines != lines:
        row.note = "They approved it anew with other lines: compare."
    row.installation_id = record.installation_id
    named = [str(f["id"]) for f in sent.get("files") or ()]
    if new or row.files_named != named:
        row.files_named = named
    if missing := not_sent(row):
        row.file_note = missing
    elif (row.file_note or "").startswith(NOT_SENT):
        row.file_note = None
    _matched(db, tenant_id, application, lines)
    if row.standing == ReceivedState.WAITING:
        row.waits = why_waits(db, row) or None
    if new:
        db.add(row)
    db.flush()
    if new and answered == "refused":
        # ended there before it was ever seen here: never made
        row.standing, row.why = ReceivedState.REFUSED, "They ended it there."
        row.waits, row.held = None, False
        db.flush()
    answer_one(db, row)
    compare_row(db, row)  # "paid there" may be heard after the receipts
    return row


# ----------------------------------------------------------------- waiting


def _categories(db: Session, row: ClaimReceived) -> dict[str, UUID]:
    """Their category id to ours, where the match names one still in use."""
    return dict(
        db.execute(
            select(ClaimCategoryMatch.other_id, ExpenseCategory.id)
            .join(
                ExpenseCategory,
                (ExpenseCategory.tenant_id == ClaimCategoryMatch.tenant_id)
                & (ExpenseCategory.id == ClaimCategoryMatch.category_id),
            )
            .where(
                ClaimCategoryMatch.tenant_id == row.tenant_id,
                ClaimCategoryMatch.application == row.application,
                ExpenseCategory.is_active.is_(True),
            )
        ).all()
    )


def why_waits(db: Session, row: ClaimReceived) -> str:
    """Why no claim of ours can be made of it yet, else ""."""
    if row.held:
        return "It may have been paid before a restore: compare first."
    if row.claimant_party is None:
        return NOT_STAFF
    matched = _categories(db, row)
    for line in row.lines:
        if line["category"] not in matched:
            name = line["category_name"]
            return (f"Say what '{name}' is under Categories from another application.")[
                :300
            ]
    if not row.after_left_ok and any(
        _left_before(
            db, row.tenant_id, row.claimant_party, date.fromisoformat(x["day"])
        )
        for x in row.lines
    ):
        return AFTER_LEFT
    if row.currency_code != company_currency(db, row.tenant_id):
        try:
            rate = day_rate(db, row.tenant_id, row.currency_code, row.claim_day)
        except ConflictError:
            rate = None
        if rate is None:
            return f"No rate for {row.currency_code} on {row.claim_day}."
    if set(row.files_named) - set(row.files_taken):
        return NO_FILES
    if any(not row.files_taken[x] for x in row.files_named):
        return BAD_FILE
    return ""


# ------------------------------------------------------------- the hand-in


def claim_id_of(row: ClaimReceived) -> UUID:
    """Worked out from the sender's id, so a second run finds the first."""
    return uuid5(
        NAMESPACE_URL,
        f"dotmac:claim:{row.tenant_id}:{row.application}:{row.other_id}",
    )


def _drafts(db: Session, row: ClaimReceived) -> list[ClaimLineDraft]:
    matched = _categories(db, row)
    recovers = (
        resolve(db, CLAIM_VAT, tenant_id=row.tenant_id) == ClaimInputVat.IMMEDIATE.value
    )
    drafts = []
    for line in row.lines:
        tax = Decimal(line.get("tax") or 0)
        words = str(line["words"])
        if line.get("visit"):
            words = f"{words} (visit {line['visit']})"
        if tax and not recovers:
            words = f"{words}. VAT {tax:.2f} inside, not taken back here"
        drafts.append(
            ClaimLineDraft(
                category_id=matched[line["category"]],
                description=words[:500],
                claimed_amount=Decimal(line["amount"]),
                expense_date=date.fromisoformat(line["day"]),
                notes=line.get("reason") or None,
                tax_amount=tax if recovers else Decimal(0),
            )
        )
    return drafts


def _make(db: Session, row: ClaimReceived, at: datetime) -> None:
    """One claim of our own with its receipts, handed in, in one save."""
    from dotmac_expenses.approval import submit_claim_for_approval  # imports this
    from dotmac_expenses.service import (
        attach_received_receipt,
        create_claim,
        wait_on_content,
    )

    scope = TenantScope(row.tenant_id)
    claim_id = claim_id_of(row)
    claimant = row.claimant_party
    assert claimant is not None  # or it waits
    who = str(running_job())
    claim = db.get(ExpenseClaim, claim_id)
    new = claim is None
    if claim is None:
        claim = create_claim(
            db,
            scope=scope,
            command=CreateClaim(
                reference=None,
                claimant_party_id=claimant,
                purpose=row.purpose,
                claim_date=row.claim_day,
                currency_code=row.currency_code,
                lines=tuple(_drafts(db, row)),
                claim_id=claim_id,
            ),
            actor_reference=who,
            recorded_at=at,
        )
    with claim_ground.acting_for(claim_id):
        link = claim_port.receiver()
        if new and link is not None:
            made = sorted(claim.lines, key=lambda x: x.sequence)
            for ours, sent in zip(made, row.lines, strict=True):
                if sent.get("project"):
                    ours.project_id = link.project(
                        db, row.tenant_id, row.application, sent["project"]
                    )
        # also those that arrived since it was first made
        road = record_files_road()
        late = _not_on_claim(db, row, claim)
        if late and (road is None or road.move is None):
            raise InvalidLifecycle("files are switched off")
        if late:  # every content before the first move, in one order
            for sha256 in _late_content(db, row, claim):
                wait_on_content(db, row.tenant_id, sha256)
        for ours, file_id in late:
            road.move(
                db,
                row.tenant_id,
                file_id,
                (RECEIVED_TYPE, row.id),
                (LINE_TYPE, ours.id),
            )
            attach_received_receipt(
                db, scope=scope, line=ours, file_id=file_id, recorded_at=at
            )
    row.claim_id = claim_id
    row.approver_there = counted_approver(db, row)
    row.standing = ReceivedState.HANDED_IN
    row.waits = None
    db.flush()
    with claim_ground.acting_for(claim_id):
        outcome = submit_claim_for_approval(
            db,
            scope=scope,
            claim_id=claim_id,
            context=PolicyContext(),
            actor_party_id=claimant,
            actor_reference=who,
            submitted_at=at,
            people=KernelPeople(db, row.tenant_id),
            proof=steps.Proof(
                claim_id,
                lambda: claim_ground.said(claim_id),
                "expenses.step_claim_submitted",
                ground=claim_ground.GROUND,
            ),
        )
    if outcome.blocked:
        codes = sorted({x.reason_code for x in outcome.evaluations})
        if "receipt.required" in codes and not_sent(row):
            raise InvalidLifecycle(NEEDS_SENT)
        raise InvalidLifecycle(f"over a limit: {', '.join(codes)}")


def _noted(row: ClaimReceived, said: str) -> None:
    """One more sentence on the received claim; what stands there is kept."""
    if said not in (row.note or ""):
        row.note = " ".join(x for x in (row.note, said) if x)[:300]


def _receipts_came(
    db: Session, row: ClaimReceived, claim: ExpenseClaim, at: datetime
) -> None:
    """Receipts that arrived after the claim was handed in. What an approver
    decides is what they were shown, so an open approval ends, the claim goes
    back to draft and is handed in again with them. Nothing approved changes."""
    if row.ended_there or set(row.files_named) - set(row.files_taken):
        return  # all of them at once
    try:
        late = _not_on_claim(db, row, claim)
    except InvalidLifecycle as changed:
        _noted(row, str(changed))
        return
    if not late:
        return
    if claim.status == ClaimStatus.APPROVED:
        twice = _used_elsewhere(db, claim, late)
        _noted(row, f"{USED_TWICE}: compare." if twice else TOO_LATE)
        return
    if claim.status != ClaimStatus.SUBMITTED:
        return
    if _used_elsewhere(db, claim, late):
        # it stays with the approver, who can reject it; approving is refused
        _noted(row, f"{USED_TWICE}: reject this one, or that one.")
        return
    from dotmac_expenses.service import _claim, _return_to_draft  # imports this

    run_id = claim.approval_run_id
    assert run_id is not None  # it is submitted
    run = lock_run(db, tenant_id=row.tenant_id, run_id=run_id)
    claim = _claim(db, tenant_id=row.tenant_id, claim_id=claim.id, lock=True)
    if (
        claim.status != ClaimStatus.SUBMITTED
        or claim.approval_run_id != run_id
        or run.state != RunState.OPEN
    ):
        return
    expire_run(db, tenant_id=row.tenant_id, run_id=run_id, reason=GIVEN_BACK)
    claim_id = claim.id
    proof = steps.Proof(
        claim_id,
        lambda: claim_ground.said(claim_id),
        "expenses.step_claim_returned",
        ground=claim_ground.GROUND,
    )
    with claim_ground.acting_for(claim_id):
        _return_to_draft(
            db,
            scope=TenantScope(row.tenant_id),
            claim=claim,
            actor_reference=str(running_job()),
            recorded_at=at,
            reason=GIVEN_BACK,
            proof=proof,
        )


def hand_in(db: Session, tenant_id: UUID, received_id: UUID, at: datetime) -> bool:
    """Make and hand in, or hand in again what was given back to draft.
    A refusal is written on the received claim and nothing else is kept."""
    row = db.scalar(
        select(ClaimReceived)
        .where(ClaimReceived.tenant_id == tenant_id, ClaimReceived.id == received_id)
        .with_for_update()
    )
    if (
        row is None
        or row.held
        or row.ended_there == "refused"
        or stopped(db, tenant_id)
    ):
        return False
    if row.standing == ReceivedState.HANDED_IN:
        claim = db.get(ExpenseClaim, row.claim_id)
        if claim is None:
            return False
        _receipts_came(db, row, claim, at)
        if claim.status != ClaimStatus.DRAFT:
            return False
    elif row.standing != ReceivedState.WAITING:
        return False
    else:
        row.claimant_party = party_of(db, tenant_id, row.claimant)
        row.approved_by = party_of(db, tenant_id, row.approver)
        if why := why_waits(db, row):
            row.waits = why
            return False
    tried = db.begin_nested()
    try:
        _make(db, row, at)
        tried.commit()
    except (ExpensesError, ApprovalError, ConflictError) as refused:
        tried.rollback()
        row.waits = str(refused)[:300]
        return False
    return True


# --------------------------------------------------------------- the answers


def _money(
    db: Session, claim: ExpenseClaim
) -> tuple[Decimal, Decimal, date | None, Decimal]:
    """``(paid, open, last day paid, owed)`` from the books; none booked,
    nothing paid. ``owed`` is what the books still hold of the claim."""
    liability = db.scalar(
        select(ClaimLiability).where(
            ClaimLiability.tenant_id == claim.tenant_id,
            ClaimLiability.claim_id == claim.id,
        )
    )
    if liability is None:
        owed = claim.total_approved_amount or Decimal(0)
        return Decimal(0), owed, None, owed
    returned = select(ClaimSettlementReversal.settlement_id).where(
        ClaimSettlementReversal.tenant_id == claim.tenant_id
    )
    days = list(
        db.scalars(
            select(ClaimLiabilitySettlement.value_date).where(
                ClaimLiabilitySettlement.tenant_id == claim.tenant_id,
                ClaimLiabilitySettlement.liability_id == liability.id,
                ClaimLiabilitySettlement.id.not_in(returned),
            )
        )
    )
    from dotmac_expenses.liability import (
        claim_liability_outstanding,
        effective_claim_liability_amount,
    )

    return (
        liability.amount_settled,
        claim_liability_outstanding(liability),
        max(days, default=None),
        effective_claim_liability_amount(liability),
    )


def standing_of(db: Session, row: ClaimReceived) -> dict[str, Any]:
    said: dict[str, Any] = {
        "state": "waiting",
        "why": row.waits,
        "owed": None,
        "paid": None,
        "open_amount": None,
        "paid_on": None,
        "why_lower": None,
    }
    if row.standing == ReceivedState.REFUSED:
        said.update(state="refused", why=row.why)
        return said
    if row.standing == ReceivedState.PAID_BEFORE:
        paid = row.paid_before or Decimal(0)
        why = "Paid before a restore of the paying application."
        if row.total > paid:
            why += f" {row.total - paid:.2f} was not paid: claim that part again."
        said.update(
            state="paid",
            why=why,
            owed=row.total,
            paid=paid,
            open_amount=row.total - paid,
            paid_on=row.paid_before_on,
        )
        return said
    claim = None if row.claim_id is None else db.get(ExpenseClaim, row.claim_id)
    if claim is None:
        return said
    lower = "; ".join(x.lowered_reason for x in claim.lines if x.lowered_reason)
    said["why_lower"] = lower[:500] or None
    if claim.status == ClaimStatus.DRAFT:
        said["why"] = row.waits or "It is handed in again."
    elif claim.status == ClaimStatus.SUBMITTED:
        said["why"] = "With the approver."
    elif claim.status == ClaimStatus.APPROVED:
        if not claim.total_approved_amount:
            said.update(state="refused", why="Approved at nothing.")
            return said
        paid, left, on, owed = _money(db, claim)
        if not paid and not owed:
            said.update(
                state="refused",
                why="Taken back here after the payment came back.",
            )
            return said
        state = "booked"
        if paid > 0:
            state = "paid" if left <= 0 else "part_paid"
        said.update(
            state=state,
            why=None
            if state != "booked" or payee_named(db, claim.tenant_id, claim.id)
            else SAY_WHERE,
            owed=owed,
            paid=paid,
            open_amount=left,
            paid_on=on,
        )
    else:  # rejected, cancelled, its approval taken back
        said.update(state="refused", why=claim.decision_reason or "Ended here.")
    return said


def answer_one(db: Session, row: ClaimReceived) -> None:
    if row.held:
        return  # silence is never a release
    said = standing_of(db, row)
    # The mark "paid there" stays (D-1924): a record taken back must not let a
    # bank file pay it again.
    if (
        row.ended_there == "paid"
        and not row.said_paid
        and said["state"] not in ("paid", "part_paid")
    ):
        return  # nothing new until the payment made there is recorded here
    share = db.get(ClaimAnswerShare, row.id)
    answered = {
        "application": row.application,
        "claim": row.other_id,
        "currency_code": row.currency_code,
        **said,
    }
    if answered["why"]:
        answered["why"] = answered["why"][:300]
    now = ClaimAnswerShare(id=row.id, tenant_id=row.tenant_id, **answered)
    if share is None:
        db.add(now)
    elif any(getattr(share, name) != value for name, value in answered.items()):
        db.merge(now)  # a row that is the same keeps its version
    if now.state == "paid" and not row.said_paid:
        row.said_paid = True


def _still_moving(db: Session, tenant_id: UUID) -> list[UUID]:
    """Every claim that may still change: left out are those answered refused,
    and those answered paid whose debt is still settled (or has none here)."""
    over = (
        select(ClaimAnswerShare.id)
        .outerjoin(
            ClaimReceived,
            (ClaimReceived.tenant_id == ClaimAnswerShare.tenant_id)
            & (ClaimReceived.id == ClaimAnswerShare.id),
        )
        .outerjoin(
            ClaimLiability,
            (ClaimLiability.tenant_id == ClaimReceived.tenant_id)
            & (ClaimLiability.claim_id == ClaimReceived.claim_id),
        )
        .where(
            ClaimAnswerShare.tenant_id == tenant_id,
            (ClaimAnswerShare.state == "refused")
            | (
                (ClaimAnswerShare.state == "paid")
                & (ClaimLiability.id.is_(None) | (ClaimLiability.status == "settled"))
            ),
        )
    )
    return list(
        db.scalars(
            select(ClaimReceived.id)
            .where(
                ClaimReceived.tenant_id == tenant_id,
                ClaimReceived.standing != ReceivedState.REFUSED,
                ClaimReceived.id.not_in(over),
            )
            .order_by(ClaimReceived.application, ClaimReceived.other_id)
        )
    )


def job(sessions: Any, scope: Any, run_context: Any) -> Any:
    """One save per claim: one claim's fault is its own."""
    now = run_context.started_at
    with sessions.transaction() as db:
        found = _still_moving(db, scope.tenant_id)
    made = 0
    for received_id in found:
        try:
            with sessions.transaction() as db:
                made += hand_in(db, scope.tenant_id, received_id, now)
                row = db.get(ClaimReceived, received_id)
                if row is not None:
                    answer_one(db, row)
        except Exception:
            logger.exception("expenses: a received claim could not be handled")
    with sessions.transaction() as db:
        found = _to_compare(db, scope.tenant_id)
    for received_id in found:
        try:
            with sessions.transaction() as db:
                if row := db.get(ClaimReceived, received_id, with_for_update=True):
                    compare_row(db, row)
        except Exception:
            logger.exception("expenses: a received claim could not be compared")
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"handed in {made}", counters={"handed_in": made})


# ----------------------------------------------------------- a person's presses


def _row(ctx: ListContext, record_id: UUID) -> ClaimReceived:
    row = ctx.db.scalar(
        select(ClaimReceived)
        .where(ClaimReceived.tenant_id == ctx.tenant_id, ClaimReceived.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.standing != ReceivedState.WAITING:
        raise ActionRefused(_NOT_WAITING)
    return row


def _not_own(ctx: ListContext, row: ClaimReceived) -> None:
    """Nobody says whether their own money goes while somebody else can."""
    claimant = row.claimant_party or party_of(ctx.db, row.tenant_id, row.claimant)
    _refuse_own(ctx, claimant)


def _refuse_own(ctx: ListContext, claimant: UUID | None) -> None:
    if claimant is None or str(claimant) != str(ctx.actor.id):
        return
    if any(x.id != claimant for x in holders(ctx.db, ctx.tenant_id, COMPARE_RIGHT)):
        raise SaidRefusal("This is your own claim: somebody else does this.")


def _after(ctx: ListContext, row: ClaimReceived) -> None:
    if row.standing == ReceivedState.WAITING:
        row.waits = why_waits(ctx.db, row) or None
    ctx.db.flush()
    answer_one(ctx.db, row)


def take_it(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Compared with the bank: it was not paid."""
    row = _row(ctx, record_id)
    _not_own(ctx, row)
    if not row.held:
        raise SaidRefusal("Nothing is to be compared for this claim.")
    if stopped(ctx.db, row.tenant_id):
        raise SaidRefusal("Confirm the restore of this application first.")
    row.held = False
    _after(ctx, row)


def was_paid(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row: ClaimReceived = _row(ctx, record_id)
    _not_own(ctx, row)
    if not row.held:
        raise SaidRefusal("Nothing is to be compared for this claim.")
    try:
        amount = Decimal(str(values.get("paid_amount") or "").replace(",", ""))
        on = date.fromisoformat(str(values.get("paid_day") or ""))
    except (ArithmeticError, ValueError):
        raise SaidRefusal("Say the day it was paid and how much.") from None
    if not amount.is_finite() or amount <= 0 or amount > row.total:
        raise SaidRefusal("The amount paid is more than nothing, at most the claim.")
    if on > company_day(ctx.db, row.tenant_id, ctx.now):
        raise SaidRefusal("The day it was paid is still to come.")
    row.standing, row.held = ReceivedState.PAID_BEFORE, False
    row.paid_before, row.paid_before_on, row.waits = _cents(amount), on, None
    if claims := _stands_on_a_claim_here(ctx.db, row):
        _noted(row, f"{USED_TWICE}: compare.")  # that one is not paid here
        for claim_id in claims:  # one sent away to be paid is paid there (D-1917)
            away = claim_sending.sent(ctx.db, row.tenant_id, claim_id)
            if away is not None and away.answer == "part_paid":
                _noted(
                    row,
                    f"{away.application} paid part of it too: ask them to stop "
                    "the rest, and for the money back.",
                )
            elif away is not None and away.answer == "paid":
                # they paid it already: refusing is no way out (D-1977)
                _noted(
                    row,
                    f"It was paid by {away.application} too: ask for the money back.",
                )
            elif why := claim_sending.why_closed_here(ctx.db, row.tenant_id, claim_id):
                _noted(row, why)
    _after(ctx, row)
    compare_row(ctx.db, row)


def another_expense(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A person says once that the two are truly different: recorded, and both
    are payable as far as this receipt goes."""
    row = ctx.db.scalar(
        select(ClaimReceived)
        .where(ClaimReceived.tenant_id == ctx.tenant_id, ClaimReceived.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ActionRefused(_NOT_THE_SAME)
    _not_own(ctx, row)
    why = str(values.get("why_different") or "").strip()
    if not why:
        raise SaidRefusal("Say why they are different expenses.")
    claim = None if row.claim_id is None else ctx.db.get(ExpenseClaim, row.claim_id)
    after = row.standing == ReceivedState.PAID_BEFORE or (
        row.standing == ReceivedState.HANDED_IN
        and claim is not None
        and _stays_approved(ctx.db, claim)
    )
    found = _same_receipts(ctx.db, row, claim, wait=True) if after else {}
    if not found:
        raise ActionRefused(_NOT_THE_SAME)
    asked = str(values.get("other_claim") or "").strip().casefold()
    numbers = {x.number for x in found.values()}
    if asked:
        numbers = {
            x for x in numbers if asked in (x.casefold(), x.split(" ")[0].casefold())
        }
    if len(numbers) != 1:
        raise SaidRefusal("Say the number of the one claim that is different.")
    said = f"{ctx.actor.id} {company_day(ctx.db, row.tenant_id, ctx.now)}: {why}"
    picked = {key: x for key, x in found.items() if x.number in numbers}
    for other in picked.values():  # either of the two claims may be their own (A2)
        _refuse_own(ctx, other.claimant)
    row.receipts_apart = {**(row.receipts_apart or {}), **dict.fromkeys(picked, said)}
    name = _shown_name(ctx.db, row, claim, next(iter(picked.values())))
    _noted(row, f"Another expense than {name}: {why}")
    ctx.db.flush()
    compare_row(ctx.db, row)


def after_left_right(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _row(ctx, record_id)
    _not_own(ctx, row)
    row.after_left_ok = True
    _after(ctx, row)


def refuse(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Before a claim of ours is made; afterwards its approver rejects it."""
    row: ClaimReceived = _row(ctx, record_id)
    _not_own(ctx, row)
    if row.held:
        raise SaidRefusal("Say first whether it was paid.")
    why = str(values.get("refused_because") or "").strip()
    if not why:
        raise SaidRefusal("Say why it is refused.")
    row.standing, row.why, row.waits = ReceivedState.REFUSED, why[:300], None
    _after(ctx, row)


def which_category(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Holds for claims not made yet; a claim made keeps its category."""
    row = ctx.db.get(ClaimCategoryMatch, record_id, with_for_update=True)
    category = ctx.db.get(ExpenseCategory, UUID(str(values["category"])))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_WAITING)
    if (
        category is None
        or category.tenant_id != ctx.tenant_id
        or not category.is_active
    ):
        raise SaidRefusal("Choose a category that is in use.")
    row.category_id = category.id
    ctx.db.flush()


def _standing(record: Mapping[str, Any]) -> str:
    held = record.get("standing")
    return str(getattr(held, "value", held)).lower()


def _waiting(record: Mapping[str, Any]) -> bool:
    return _standing(record) == "waiting"


def _press(code: str, said: str, run: Any, **more: Any) -> Any:
    more.setdefault("applies_to", _waiting)
    more.setdefault("unavailable", _NOT_WAITING)
    return action(code, _words(code, said), COMPARE_RIGHT, run, **more)


_NOT_THE_SAME: Final = _words("not_the_same", "No other claim holds the same receipt")


def _has_same(record: Mapping[str, Any]) -> bool:
    return bool(record.get("same_receipt"))


_NOTHING_ABOVE: Final = _words(
    "nothing_above", "Nothing paid there is waiting to be recorded"
)
ACTIONS: Final = (
    _press(
        "another_expense",
        "These are different expenses",
        another_expense,
        ask=(
            ActionField(
                "other_claim",
                _words("other_claim", "The other claim, where more than one"),
                max_length=80,
            ),
            ActionField(
                "why_different",
                _words("why_different", "Why they differ"),
                required=True,
                max_length=200,
            ),
        ),
        applies_to=_has_same,
        unavailable=_NOT_THE_SAME,
        confirm=_words(
            "another_expense_confirm",
            "Have you compared both: are they two expenses, each to be paid?",
        ),
    ),
    action(
        "paid_above",
        _words("paid_above", "Paid there above what is approved"),
        _PAY_RIGHT,
        paid_above,
        ask=(
            ActionField(
                "pay_from",
                _words("pay_from", "Bank or cash account"),
                "select",
                True,
                _cash_options,
            ),
            ActionField(
                "payment_date", _words("payment_date", "Paid on"), "date", True
            ),
            ActionField(
                "payment_reference",
                _words("payment_reference", "Payment reference"),
                required=True,
                max_length=160,
            ),
            ActionField(
                "bank_account",
                _words(
                    "bank_account",
                    "Bank account (only where several share the ledger account)",
                ),
                "select",
                options=_bank_options,
            ),
        ),
        applies_to=_paid_there,
        unavailable=_NOTHING_ABOVE,
        works_out=_paid_above_works,
        confirm=_words(
            "paid_above_confirm",
            "Record that this person owes this amount back?",
        ),
    ),
    _press(
        "take_it",
        "Not paid: take it",
        take_it,
        confirm=_words("take_it_confirm", "Have you compared: it was not paid?"),
    ),
    _press(
        "was_paid",
        "It was paid",
        was_paid,
        confirm=_words(
            "was_paid_confirm",
            "No claim is made here: its cost and payment are entered in the "
            "books by hand.",
        ),
        ask=(
            ActionField("paid_day", _words("paid_day", "Paid on"), "date", True),
            ActionField(
                "paid_amount", _words("paid_amount", "Amount paid"), "number", True
            ),
        ),
    ),
    _press(
        "after_left_right",
        "Days after they left are right",
        after_left_right,
        confirm=_words("after_left_confirm", "Is a day after their last day right?"),
    ),
    _press(
        "refuse",
        "Refuse it",
        refuse,
        ask=(
            ActionField(
                "refused_because",
                _words("refused_because", "Why"),
                required=True,
                max_length=300,
            ),
        ),
    ),
)
CATEGORY_ACTIONS: Final = (
    action(
        "which_category",
        _words("which_category", "Which category is this?"),
        MATCH_RIGHT,
        which_category,
        ask=(
            ActionField(
                "category",
                _words("category", "Our category"),
                kind="record",
                record="expense_category",
                required=True,
            ),
        ),
    ),
)


# ---------------------------------------------------------- the published list


_FIELDS: Final = (
    "claim",
    "state",
    "why",
    "currency",
    "owed",
    "paid",
    "open",
    "paid_on",
    "why_lower",
)


def _amount(value: Any) -> str | None:
    return None if value is None else str(value)


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "claim": row.claim,
        "state": row.state,
        "why": row.why,
        "currency": row.currency_code,
        "owed": _amount(row.owed),
        "paid": _amount(row.paid),
        "open": _amount(row.open_amount),
        "paid_on": None if row.paid_on is None else row.paid_on.isoformat(),
        "why_lower": row.why_lower,
    }


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application that sent a claim reads its answer."""
    return ClaimAnswerShare.application == principal.application


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ClaimAnswerShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
    rows_for=_rows_for,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "ACTIONS",
    "CATEGORY_ACTIONS",
    "COMPARE_RIGHT",
    "DECLARATION",
    "MATCH_RIGHT",
    "READ_SCOPE",
    "RECEIVED_TYPE",
    "RESOURCE",
    "SOURCE",
    "STAFF_POINT",
    "ReceivedState",
    "all_double",
    "answer_one",
    "closed_to_people",
    "compare",
    "compare_row",
    "debt_id",
    "hand_in",
    "job",
    "left_over",
    "lock_of_debt",
    "lock_paid_there",
    "note_unrecorded",
    "of_claim",
    "paid_above",
    "paid_twice",
    "router",
    "take",
    "unrecorded",
    "use_same_receipt_notice",
    "why_double",
    "why_ended",
    "why_not_paid_twice",
    "why_paid_there",
    "why_receipt_twice",
    "why_waits",
]
