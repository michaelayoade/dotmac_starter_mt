"""The link between accounting and approvals: who may approve closing,
reopening or locking a month is the organisation's, there. Whoever asked and
whoever presses are never among the approvers. Runs exactly when both run."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_approvals import (
    PROCESS_POINT,
    ApprovalError,
    DecisionAction,
    Definition,
    KernelPeople,
    ProcessDeclaration,
    ProcessSettings,
    RegisteredProcess,
    RunState,
    Step,
    StepKind,
    Who,
    WhoKind,
    approved_by,
    cancel_for_ended_subject,
    get_run,
    record_vote,
    start_run,
    take_clearance,
)
from dotmac_kernel.contributions import Contribution, LetsSee, Partner
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select

from dotmac_accounting import month_approval, month_end
from dotmac_accounting.models import FiscalPeriod, PeriodEvent
from dotmac_accounting.posting_settings import MONTH_APPROVALS_POINT


def _process(act: str, permission: str, title: str) -> Any:
    code = f"accounting.month_{act}"
    return ProcessDeclaration(
        code=code,
        subject_type="accounting.fiscal_period",
        facts=(),
        own_people=(),
        commands=(f"{code}.act",),
        act_permission=permission,
        title=title,
        kind="fiscal_period",
        default_definition=Definition(
            otherwise=(
                Step(
                    StepKind.APPROVAL,
                    "Approver",
                    (Who(WhoKind.ROLE, "head_of_finance"),),
                ),
            )
        ),
        default_settings=ProcessSettings(allow_own_approval=False),
    )


PROCESS: Final = {
    "close": _process("close", "accounting.period.close", "Closing a month"),
    "reopen": _process("reopen", "accounting.period.reopen", "Reopening a month"),
    "lock": _process("lock", "accounting.period.reopen", "Locking a month"),
}


#: Approval is off there, or its path asks nobody.
_NOBODY: Final = (
    "Approvals asks nobody for this. Switch approval on there, or switch month "
    "approval off here."
)


#: What whoever is asked reads of the books' own records: which month. The rest
#: of the words are counts of open lines and the asker's own reason.
_MONTH_SEEN: Final = LetsSee(
    ("accounting.fiscal_period.name",),
    "Who is asked to decide sees which month is asked about.",
)


def _refused(words: str) -> ConflictError:
    return ConflictError(words, code="blocked")


class MonthApprovals:
    def ask(
        self,
        db: Any,
        tenant_id: UUID,
        period_id: UUID,
        act: str,
        digest: str,
        *,
        title: str,
        actor_id: UUID,
        earlier: list[UUID],
    ) -> UUID:
        process = PROCESS[act]
        try:
            for run_id in earlier:
                run = get_run(db, tenant_id=tenant_id, run_id=run_id)
                # only an open one says "already": a finished one not used
                # may be one that can't be, so asking again ends it
                if run.state == RunState.OPEN:
                    if run.content_digest == digest:
                        raise _refused("It is already asked.")
                    why = "The month or the reason changed since it was asked"
                elif run.state == RunState.COMPLETED and run.acted_at is None:
                    why = "Asked again before it was used"
                else:
                    continue
                cancel_for_ended_subject(
                    db,
                    tenant_id=tenant_id,
                    run_id=run.id,
                    ended_by=actor_id,
                    reason=why,
                )
            run = start_run(
                db,
                tenant_id=tenant_id,
                declaration=process,
                subject_id=str(period_id),
                content_digest=digest,
                command=process.commands[0],
                submitted_by=actor_id,
                own_people={},
                facts={},
                idempotency_key=f"{process.code}:{period_id}:{len(earlier)}",
                people=KernelPeople(db, tenant_id),
                title=title,
            )
        except ApprovalError:
            raise _refused("Nobody can be asked to approve this.") from None
        if run.state == RunState.COMPLETED:
            raise _refused(_NOBODY)
        return run.id

    def cleared(
        self,
        db: Any,
        tenant_id: UUID,
        period_id: UUID,
        act: str,
        digest: str,
        *,
        run_id: UUID,
        actor_id: UUID,
    ) -> str:
        process = PROCESS[act]
        run = get_run(db, tenant_id=tenant_id, run_id=run_id)
        if run.state == RunState.OPEN:
            raise _refused("The approval is not given yet.")
        if run.state == RunState.CANCELLED or run.content_digest != digest:
            raise _refused("The month changed since it was asked: ask again.")
        if run.state != RunState.COMPLETED:
            raise _refused("It was turned down: ask again.")
        if run.acted_at is not None:
            raise _refused("Ask for approval first.")
        approvers = approved_by(db, tenant_id=tenant_id, run_id=run_id)
        if not approvers:
            raise _refused(_NOBODY)
        if actor_id in approvers:
            raise _refused(
                "Somebody else must press it: you approved it. Asking again ends "
                "this approval."
            )
        if run.submitted_by in approvers:
            raise _refused("Whoever asked approved it: ask again.")
        try:
            take_clearance(
                db,
                tenant_id=tenant_id,
                declaration=process,
                run_id=run.id,
                subject_id=str(period_id),
                content_digest=digest,
                command=process.commands[0],
                acted_by=actor_id,
                act_key=f"{process.code}:{run.id}",
            )
        except ApprovalError:
            raise _refused("Ask for approval first.") from None
        named = ",".join(sorted(str(person) for person in approvers))
        return f"approval:{run.id} approved by {named}"[:255]


def _asking(db: Any, tenant_id: UUID, run_id: UUID) -> Any:
    return db.scalar(
        select(PeriodEvent)
        .where(
            PeriodEvent.tenant_id == tenant_id,
            PeriodEvent.approval_reference == str(run_id),
            PeriodEvent.event_kind.in_([f"ask_{act}" for act in PROCESS]),
        )
        .limit(1)
    )


def _stands(act: str) -> Any:
    def stands(db: Any, tenant_id: UUID, subject_id: str, run_id: UUID) -> str | None:
        period = db.get(FiscalPeriod, UUID(subject_id))
        if period is None or period.tenant_id != tenant_id:
            return None
        status = str(getattr(period.status, "value", period.status))
        if status not in month_approval.ACTS[act]:
            return None
        asking = _asking(db, tenant_id, run_id)
        if asking is None:
            return None
        return month_approval.digest(db, period, act, month_approval.reason_of(asking))

    return stands


def _explain(act: str) -> Any:
    def explain(
        db: Any, tenant_id: UUID, subject_id: str
    ) -> tuple[tuple[str, str], ...]:
        """Why this act was asked, and which controls stand open with how many
        lines. The words don't know their reader, so no line and no amount: those
        are on the month's page, by its own rights."""
        period = db.get(FiscalPeriod, UUID(subject_id))
        if period is None or period.tenant_id != tenant_id:
            return ()
        said = [("Open", words) for words in month_end.open_control_counts(db, period)]
        before = month_approval.asked(db, tenant_id, period.id, act)
        if before and (why := month_approval.reason_of(before[0])):
            said.insert(0, ("Why", why))
        return tuple(said)

    return explain


def _decide(process: Any) -> Any:
    """A vote from the approvals inbox is recorded; the month is moved by the
    person who presses."""

    def decide(db: Any, _: Any, ballot: Any, people: Any) -> None:
        record_vote(
            db,
            tenant_id=ballot.tenant_id,
            declaration=process,
            subject_id=ballot.subject_id,
            shown=ballot.shown,
            actor_id=ballot.actor_id,
            vote=ballot.vote,
            reason=ballot.reason or None,
            on_behalf_of=ballot.on_behalf_of,
            people=people,
        )

    return decide


module = ModuleManifest(
    code="accounting_approvals",
    version="0.1.0",
    joins=("accounting", "approvals"),
    effects=("none",),
    contributions=(
        Contribution(MONTH_APPROVALS_POINT, Partner("approvals", MonthApprovals())),
        *(
            Contribution(
                PROCESS_POINT,
                RegisteredProcess(
                    code=p.code,
                    declaration=p,
                    decide=_decide(p),
                    votes=tuple(DecisionAction),
                    send_back=_decide(p),
                    explain=_explain(act),
                    stands=_stands(act),
                    watched=((FiscalPeriod, "id"),),
                ),
                lets_see=_MONTH_SEEN,
            )
            for act, p in PROCESS.items()
        ),
    ),
)

__all__ = ["PROCESS", "module"]
