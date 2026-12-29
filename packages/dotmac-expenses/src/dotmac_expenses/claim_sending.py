"""An expense claim made and approved here and paid in another application
(D-1364), where it is made.

While "Who pays staff claims" names an application, approving a claim puts it on
the list ``claims_to_pay`` in the same save and nothing is booked or paid here.
Finance's answers (``claim_answers``: claim, state, why, currency, owed, paid,
open, paid_on, why_lower) are read, never typed. Only its "refused" takes the
approval back, by a job. A claim goes once: claimed again, it is a new number.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_approvals import RunView, StepState
from dotmac_files import download_target, installed_provider, open_checked
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_kind import action
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    SentFile,
    publish_router,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from dotmac_expenses import claim_ground, claim_port, steps
from dotmac_expenses.claim_records import ClaimMoney, ClaimSent, ClaimToPayShare
from dotmac_expenses.contracts import ClaimStatus, InvalidLifecycle
from dotmac_expenses.models import (
    AdvanceStatus,
    CashAdvance,
    ClaimLiability,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
    PaidBy,
)

logger = logging.getLogger(__name__)

#: The list, and the key scopes that read it and its receipts.
RESOURCE: Final = "claims_to_pay"
READ_SCOPE: Final = "expenses.claim_to_pay.share"
FILES_SCOPE: Final = "expenses.claim_to_pay.files"
SWITCH: Final = "expenses.claim_money.switch"
#: The flow that reads what finance answers, and the list it reads.
ANSWERS_FLOW: Final = "claim_answers"
_HELD_THERE: Final = ("waiting", "booked", "part_paid", "paid")
_DONE: Final = ("paid", "refused")
_CENT: Final = Decimal("0.01")


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"expenses.claim_money.{name}", said)


_NO_ANSWERS: Final = _words(
    "no_answers",
    "No application's answers about claims have been read here yet: connect it first",
)
_ALREADY: Final = _words("already", "Claims are paid elsewhere already")
_HERE: Final = _words("here", "Claims are paid here")
_SETTLED: Final = _words("settled", "It is paid or refused already")


# ------------------------------------------------------------------ the switch


def switch(db: Session, tenant_id: UUID, *, lock: str = "") -> ClaimMoney | None:
    query = select(ClaimMoney).where(ClaimMoney.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update(read=lock == "share").execution_options(
            populate_existing=True
        )
    return db.scalar(query)


def paid_by(db: Session, tenant_id: UUID, *, lock: str = "") -> str:
    """The application that pays claims approved now, else ""."""
    found = switch(db, tenant_id, lock=lock)
    return "" if found is None else found.application or ""


def sent(db: Session, tenant_id: UUID, claim_id: UUID) -> ClaimSent | None:
    return db.scalar(
        select(ClaimSent).where(
            ClaimSent.tenant_id == tenant_id, ClaimSent.id == claim_id
        )
    )


def why_closed_here(db: Session, tenant_id: UUID, claim_id: UUID) -> str:
    """Why nothing books, pays or takes this claim back here, else ""."""
    row = sent(db, tenant_id, claim_id)
    if row is None or row.answer == "refused":
        return ""
    return f"It is with {row.application}: ask them to refuse it."


def not_here(db: Session, tenant_id: UUID, what: str) -> None:
    """A new cash advance or card claim is finance's while they pay claims."""
    if name := paid_by(db, tenant_id, lock="share"):
        raise InvalidLifecycle(f"{name} pays staff claims: {what} there")


def _still_open(db: Session, tenant_id: UUID) -> list[str]:
    """What must be finished here before claims go elsewhere."""
    found = []
    live = exists().where(
        ClaimLiability.tenant_id == ExpenseClaim.tenant_id,
        ClaimLiability.claim_id == ExpenseClaim.id,
    )
    if db.scalar(
        select(ExpenseClaim.id)
        .where(
            ExpenseClaim.tenant_id == tenant_id,
            ExpenseClaim.status == ClaimStatus.SUBMITTED,
        )
        .limit(1)
    ):
        found.append("claims waiting for approval")
    if db.scalar(
        select(ExpenseClaim.id)
        .where(
            ExpenseClaim.tenant_id == tenant_id,
            ExpenseClaim.status == ClaimStatus.APPROVED,
            ExpenseClaim.total_approved_amount > 0,
            ExpenseClaim.paid_by != PaidBy.COMPANY_CARD.value,
            ~live,
            ~exists().where(
                ClaimSent.tenant_id == ExpenseClaim.tenant_id,
                ClaimSent.id == ExpenseClaim.id,
            ),
        )
        .limit(1)
    ):
        found.append("approved claims not booked")
    if db.scalar(
        select(ClaimLiability.id)
        .where(
            ClaimLiability.tenant_id == tenant_id,
            ClaimLiability.status.in_(("open", "partially_settled")),
            ClaimLiability.paid_by != PaidBy.COMPANY_CARD.value,
        )
        .limit(1)
    ):
        found.append("claims not paid")
    if db.scalar(
        select(CashAdvance.id)
        .where(
            CashAdvance.tenant_id == tenant_id,
            CashAdvance.status.not_in(
                (
                    AdvanceStatus.REJECTED,
                    AdvanceStatus.SETTLED,
                    AdvanceStatus.CANCELLED,
                )
            ),
        )
        .limit(1)
    ):
        found.append("cash advances not used up")
    return found


def _row(ctx: ListContext) -> ClaimMoney:
    found = switch(ctx.db, ctx.tenant_id, lock="update")
    if found is None:
        found = ClaimMoney(id=uuid4(), tenant_id=ctx.tenant_id)
        ctx.db.add(found)
        ctx.db.flush()
    return found


def _answering(db: Session, tenant_id: UUID) -> set[str]:
    road = claim_port.payer()
    return set() if road is None else road.answering(db, tenant_id)


def _offered(ctx: ListContext) -> list[tuple[str, str]]:
    return [(name, name) for name in sorted(_answering(ctx.db, ctx.tenant_id))]


def send_to(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """ "Staff claims are paid by <application>"."""
    name = str(values.get("paid_by") or "")
    if not name or name not in _answering(ctx.db, ctx.tenant_id):
        raise ActionRefused(_NO_ANSWERS)
    road = claim_port.receiver()
    if road is not None and name in road.reading(ctx.db, ctx.tenant_id):
        raise SaidRefusal(f"Claims of {name} are paid here: stop that first.")
    found = _row(ctx)
    if found.application:
        raise ActionRefused(_ALREADY)
    if left := _still_open(ctx.db, ctx.tenant_id):
        raise SaidRefusal(f"Finish these here first: {'; '.join(left)}.")
    found.application = name
    found.switched_at, found.switched_by = ctx.now, ctx.actor.id
    ctx.db.flush()
    return found.id


def bring_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """At once, for claims approved from now on. What was sent stays with them
    until they paid or refused it: each sent claim carries its application, and
    every road here asks that and not the switch."""
    found = _row(ctx)
    if not found.application:
        raise ActionRefused(_HERE)
    found.application = None
    found.switched_at, found.switched_by = ctx.now, ctx.actor.id
    ctx.db.flush()


SEND_TO: Final = action(
    "send_to",
    _words("send_to", "Staff claims are paid by another application"),
    SWITCH,
    send_to,
    on="list",
    ask=(
        ActionField(
            "paid_by",
            _words("application", "Application"),
            kind="select",
            options=_offered,
        ),
    ),
    confirm=_words(
        "send_to_confirm",
        "Approved claims go to that application to be paid, with their receipts "
        "and what was typed at each line.",
    ),
    refusals=(_NO_ANSWERS, _ALREADY),
)
BRING_BACK: Final = action(
    "bring_back",
    _words("bring_back", "Pay staff claims here again"),
    SWITCH,
    bring_back,
    applies_to=lambda row: bool(row.get("application")),
    unavailable=_HERE,
    refusals=(_HERE,),
    confirm=_words(
        "bring_back_confirm",
        "Claims from now on are paid here. What was sent stays with the other "
        "application until it paid or refused it.",
    ),
)


# ------------------------------------------- where they no longer answer
# Only for a claim neither paid nor refused, and only once no connection from
# its application is read here: then a person says what became of it.


def _stuck(ctx: ListContext, record_id: UUID, *, lock: bool = True) -> ClaimSent:
    """``lock=False`` for the preview, which may not lock a row."""
    query = select(ClaimSent).where(
        ClaimSent.tenant_id == ctx.tenant_id, ClaimSent.id == record_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = ctx.db.scalar(query)
    if row is None or row.answer in _DONE:
        raise ActionRefused(_SETTLED)
    if row.application in _answering(ctx.db, ctx.tenant_id):
        raise SaidRefusal(
            f"{row.application} still answers: wait for its answer, or switch "
            "off that connection first."
        )
    claimant = ctx.db.scalar(
        select(ExpenseClaim.claimant_party_id).where(
            ExpenseClaim.tenant_id == ctx.tenant_id, ExpenseClaim.id == record_id
        )
    )
    if claimant is not None and str(claimant) == str(ctx.actor.id):
        if any(x.id != claimant for x in holders(ctx.db, ctx.tenant_id, SWITCH)):
            raise SaidRefusal("This is your own claim: somebody else does this.")
    return row


def _said_what_became(values: Mapping[str, Any]) -> str:
    if str(values.get("compared") or "").lower() not in ("true", "on", "1", "yes"):
        raise SaidRefusal("Compare with the bank first, and tick that you did.")
    what = str(values.get("what_became") or "").strip()
    if not what:
        raise SaidRefusal("Say what became of the application.")
    return what


def _answered(db: Session, row: ClaimSent, state: str) -> None:
    row.answer = state
    share = db.get(ClaimToPayShare, row.id)
    if share is not None:
        share.answered = state  # they read it if they come back
        share.said_here = True
    db.flush()


def paid_there(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The approval stays and nothing is booked or paid here. A part left unpaid
    is claimed again, with both approvers: never paid by itself."""
    row = _stuck(ctx, record_id)
    what = _said_what_became(values)
    claim = ctx.db.get(ExpenseClaim, record_id)
    owed = row.owed
    if owed is None and claim is not None:
        owed = claim.total_approved_amount
    try:
        amount = Decimal(str(values.get("paid_amount") or "").replace(",", ""))
        day = date.fromisoformat(str(values.get("paid_day") or ""))
    except (ArithmeticError, ValueError):
        raise SaidRefusal("Say the day it was paid and how much.") from None
    if not amount.is_finite() or amount <= 0 or (owed is not None and amount > owed):
        raise SaidRefusal("The amount paid is more than nothing, at most what is owed.")
    if row.paid and amount < row.paid:
        raise SaidRefusal(f"{row.application} said {row.paid:,.2f} was paid.")
    if day > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise SaidRefusal("It was not paid on a day still to come.")
    owed = amount if owed is None else owed
    left = owed - amount
    row.owed, row.paid, row.open_amount, row.paid_on = owed, amount, left, day
    row.why = (
        f"{left:,.2f} was not paid: claim that part again. {what}"[:300]
        if left
        else what[:300]
    )
    row.said_here = True
    _answered(ctx.db, row, "paid")


def not_paid_there(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """The job takes the approval back and the person claims again, with both
    approvers asked here."""
    row = _stuck(ctx, record_id)
    confirm_worked()
    what = _said_what_became(values)
    if row.paid:
        raise SaidRefusal("A part was paid there: say how much.")
    row.why = f"{row.application} is gone: {what}"[:300]
    row.said_here = True
    _answered(ctx.db, row, "refused")


def _not_paid_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """Which rows can be said so, before anything is written."""
    row = _stuck(ctx, UUID(str(record_id)), lock=False)
    if row.paid:
        raise SaidRefusal("A part was paid there: say how much.")
    return Worked(columns=("Claim", "Paid by"), rows=((row.number, row.application),))


def _open_there(record: Mapping[str, Any]) -> bool:
    return record.get("answer") not in _DONE


def _gone_questions() -> tuple[ActionField, ...]:
    return (
        ActionField(
            "compared",
            _words("compared", "Compared with the bank"),
            kind="checkbox",
            required=True,
        ),
        ActionField(
            "what_became",
            _words("what_became", "What became of the application"),
            required=True,
            max_length=200,
            help=_words("claimant_reads", "The person who claimed reads this"),
        ),
    )


PAID_THERE: Final = action(
    "paid_there",
    _words("paid_there", "It was paid there"),
    SWITCH,
    paid_there,
    ask=(
        ActionField("paid_day", _words("paid_day", "Paid on"), "date", True),
        ActionField(
            "paid_amount", _words("paid_amount", "Amount paid"), "number", True
        ),
        *_gone_questions(),
    ),
    applies_to=_open_there,
    unavailable=_SETTLED,
    refusals=(_SETTLED,),
)
NOT_PAID_THERE: Final = action(
    "not_paid_there",
    _words("not_paid_there", "It was not paid there"),
    SWITCH,
    not_paid_there,
    ask=_gone_questions(),
    applies_to=_open_there,
    unavailable=_SETTLED,
    refusals=(_SETTLED,),
    works_out=_not_paid_works,
    bulk="each",
    confirm=_words(
        "not_paid_confirm",
        "Their approval is taken back here and they are claimed again.",
    ),
)


# ------------------------------------------------------------------- approving


def _share_lines(db: Session, claim: ExpenseClaim) -> list[dict[str, Any]]:
    """What was approved of each line: a line lowered to nothing is left out."""
    said = []
    for line in claim.lines:
        allowed = line.approved_amount or Decimal(0)
        if not allowed:
            continue
        category = db.get(ExpenseCategory, line.category_id)
        tax = (line.tax_amount or Decimal(0)) * allowed / line.claimed_amount
        said.append(
            {
                "day": line.expense_date.isoformat(),
                "words": line.description,
                "category": str(line.category_id),
                "category_name": "" if category is None else category.name,
                "amount": str(allowed),
                "tax": str(tax.quantize(_CENT, rounding=ROUND_HALF_UP)),
                "why_lower": line.lowered_reason,
                "reason": line.notes,
                "project": None if line.project_id is None else str(line.project_id),
                "visit": line.visit_name,
                "files": [str(x.file_id) for x in line.receipts],
            }
        )
    return said


def approved(db: Session, tenant_id: UUID, claim: ExpenseClaim, run: RunView) -> None:
    """In the save that approves. Refused where the two people can't travel by
    finance's own staff ids."""
    from dotmac_expenses import claim_received  # it imports this

    if claim_received.of_claim(db, tenant_id, claim.id) is not None:
        return  # received from another application: never sent on
    name = paid_by(db, tenant_id, lock="share")
    if not name or claim.paid_by == PaidBy.COMPANY_CARD.value:
        return
    if not (claim.total_approved_amount or Decimal(0)):
        return  # approved at nothing: nothing is owed anywhere
    voters = [
        step.completed_by
        for step in run.steps
        if step.state is StepState.DONE and step.completed_by is not None
    ]
    road = claim_port.payer()
    if road is None or not voters:
        raise InvalidLifecycle(
            f"{name} pays staff claims: a claim needs an approver to be sent there"
        )
    claimant = road.staff_id(db, tenant_id, name, claim.claimant_party_id)
    approver = road.staff_id(db, tenant_id, name, voters[-1])
    if claimant is None or approver is None:
        who = "the claimant" if claimant is None else "the approver"
        raise InvalidLifecycle(
            f"{name} pays staff claims: link {who} under Staff from another system"
        )
    number = claim.reference or str(claim.id)
    db.add(
        ClaimSent(
            id=claim.id,
            tenant_id=tenant_id,
            application=name,
            number=number,
            only_there=False,
            currency_code=claim.currency_code,
        )
    )
    db.add(
        ClaimToPayShare(
            id=claim.id,
            tenant_id=tenant_id,
            application=name,
            number=number,
            claimant=claimant,
            approver=approver,
            approved_at=claim.decided_at,
            purpose=claim.purpose,
            claim_date=claim.claim_date,
            currency_code=claim.currency_code,
            lines=_share_lines(db, claim),
        )
    )
    db.flush()


# ----------------------------------------------------------- what they answer


def _decimal(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def take_answer(db: Any, record: Any) -> None:
    """The flow's ``apply``. A claim finance holds and this database no longer
    has (after our restore) is listed, not guessed."""
    said = record.payload
    if said.get("deleted"):
        return
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("an answer names the application that sends it")
    sent_ = said["record"]
    state = str(sent_["state"])
    claim_id = UUID(str(sent_["claim"]))
    row = db.scalar(
        select(ClaimSent)
        .where(ClaimSent.tenant_id == record.tenant_id, ClaimSent.id == claim_id)
        .with_for_update()
    )
    if row is None:
        if state not in _HELD_THERE:
            return
        row = ClaimSent(
            id=claim_id,
            tenant_id=record.tenant_id,
            application=application,
            number="a claim only finance has",
            only_there=True,
        )
        db.add(row)
    if row.application != application:
        return
    # a refusal is final here (the approval is taken back), and so is what a
    # person said became of it: a later answer only warns
    if row.said_here or row.answer == "refused":
        if state != row.answer:
            said = state.replace("_", " ")
            row.why = (
                f"{application} now says {said}: compare before anything is paid again"
            )[:300]
            db.flush()
        return
    row.currency_code = str(sent_.get("currency") or row.currency_code or "") or None
    row.answer = state
    row.why = str(sent_.get("why") or "")[:300] or None
    row.why_lower = str(sent_.get("why_lower") or "")[:500] or None
    row.owed = _decimal(sent_.get("owed"))
    row.paid = _decimal(sent_.get("paid"))
    row.open_amount = _decimal(sent_.get("open"))
    row.paid_on = date.fromisoformat(sent_["paid_on"]) if sent_.get("paid_on") else None
    share = db.get(ClaimToPayShare, claim_id)
    if share is not None and share.answered != state:
        share.answered = state
    db.flush()


def told_of(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """What the claim's own list and page say of one that is paid elsewhere."""
    found = {}
    for row in db.scalars(
        select(ClaimSent).where(
            ClaimSent.tenant_id == scope.tenant_id, ClaimSent.id.in_(ids)
        )
    ):
        state = (row.answer or "not read yet").replace("_", " ")
        why = f": {row.why}" if row.why else ""
        found[row.id] = f"With {row.application}, {state}{why}"
    return found


# -------------------------------------------------- an approval finance refused


def _refused(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(ClaimSent.id)
            .join(
                ExpenseClaim,
                (ExpenseClaim.tenant_id == ClaimSent.tenant_id)
                & (ExpenseClaim.id == ClaimSent.id),
            )
            .where(
                ClaimSent.tenant_id == tenant_id,
                ClaimSent.answer == "refused",
                ExpenseClaim.status == ClaimStatus.APPROVED,
            )
        )
    )


def take_back(db: Session, tenant_id: UUID, claim_id: UUID, at: Any) -> int:
    """The existing withdrawal of the approval, with finance's reason."""
    from dotmac_expenses.service import withdraw_claim_approval  # it imports this

    row = db.scalar(
        select(ClaimSent)
        .where(ClaimSent.tenant_id == tenant_id, ClaimSent.id == claim_id)
        .with_for_update()
    )
    if row is None or row.answer != "refused":
        return 0
    who = str(running_job())
    proof = steps.Proof(
        claim_id,
        lambda: claim_ground.said(claim_id),
        "expenses.step_claim_approval_withdrawn",
        ground=claim_ground.GROUND,
    )
    with claim_ground.acting_for(claim_id):
        withdraw_claim_approval(
            db,
            scope=TenantScope(tenant_id),
            claim_id=claim_id,
            actor_reference=who,
            decision_reference=f"refused by {row.application}"[:255],
            withdrawn_at=at,
            reason=row.why or f"{row.application} refused it",
            proof=proof,
        )
    return 1


def job(sessions: Any, scope: Any, run_context: Any) -> Any:
    """One save per claim: one claim's fault is its own."""
    now = run_context.started_at
    with sessions.transaction() as db:
        found = _refused(db, scope.tenant_id)
    done = 0
    for claim_id in found:
        try:
            with sessions.transaction() as db:
                done += take_back(db, scope.tenant_id, claim_id, now)
        except Exception:
            logger.exception("expenses: a refused claim could not be taken back")
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"taken back {done}", counters={"taken_back": done})


# ---------------------------------------------------------- the published list


_FIELDS: Final = (
    "number",
    "claimant",
    "approver",
    "approved_at",
    "purpose",
    "day",
    "currency",
    "lines",
    "answered",
    "said_here",
)


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "number": row.number,
        "claimant": row.claimant,
        "approver": row.approver,
        "approved_at": row.approved_at.isoformat(),
        "purpose": row.purpose,
        "day": row.claim_date.isoformat(),
        "currency": row.currency_code,
        "lines": list(row.lines),
        "answered": row.answered,
        "said_here": row.said_here,
    }


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application a claim was sent to reads it."""
    return ClaimToPayShare.application == principal.application


def _receipts(db: Session, tenant_id: UUID, claim_id: UUID) -> list[ExpenseReceipt]:
    """Only while the claim stands approved: otherwise no file leaves."""
    return list(
        db.scalars(
            select(ExpenseReceipt)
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
                ExpenseReceipt.tenant_id == tenant_id,
                ExpenseClaimLine.claim_id == claim_id,
                ExpenseClaimLine.approved_amount > 0,
                ExpenseClaim.status == ClaimStatus.APPROVED,
            )
            .order_by(ExpenseReceipt.file_id)
        )
    )


def _files(db: Session, principal: Any, row: Any) -> Sequence[SentFile]:
    return [
        SentFile(str(x.file_id), x.original_filename, x.size_bytes, x.sha256)
        for x in _receipts(db, principal.tenant_id, row.id)
    ]


def _file_bytes(db: Session, principal: Any, row: Any, file_id: str) -> Iterator[bytes]:
    wanted = UUID(file_id)
    if all(x.file_id != wanted for x in _receipts(db, principal.tenant_id, row.id)):
        return iter(())
    scope = TenantScope(principal.tenant_id)
    target = download_target(db, scope=scope, file_id=wanted)
    content = open_checked(
        installed_provider(target.provider_code), scope=scope, target=target
    )
    return iter(lambda: content.read(65536), b"")


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ClaimToPayShare,
    scopes=ResourceScopes(read=READ_SCOPE, file_read=FILES_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a refused claim is answered, not removed
    rows_for=_rows_for,
    files=_files,
    file_bytes=_file_bytes,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "ANSWERS_FLOW",
    "BRING_BACK",
    "DECLARATION",
    "FILES_SCOPE",
    "NOT_PAID_THERE",
    "PAID_THERE",
    "READ_SCOPE",
    "RESOURCE",
    "SEND_TO",
    "SWITCH",
    "approved",
    "job",
    "not_here",
    "paid_by",
    "router",
    "sent",
    "switch",
    "take_answer",
    "take_back",
    "told_of",
    "why_closed_here",
]
