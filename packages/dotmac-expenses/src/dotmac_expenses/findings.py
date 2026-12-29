"""What the limits found when a claim was handed in, shown on its page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final
from uuid import UUID

from dotmac_approvals import KernelPeople, WhoKind, approval_steps, stuck_steps
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_expenses import switched_off
from dotmac_expenses.advance_approval import ADVANCE_PROCESS
from dotmac_expenses.approval import CLAIM_PROCESS
from dotmac_expenses.contracts import EvaluationResult
from dotmac_expenses.models import (
    CashAdvance,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpensePolicyEvaluation,
    ExpensePolicyRule,
)

_SAID: Final = {
    "category.line_limit": "More than one line of this kind may be",
    "category.claim_limit": "More than one claim of this kind may be",
    "receipt.required": "A receipt is needed",
}
_BADGE: Final = {
    EvaluationResult.WARNING: ("Warning", "warning"),
    EvaluationResult.APPROVAL_REQUIRED: ("Needs approval", "warning"),
    EvaluationResult.BLOCKED: ("Stopped", "negative"),
}


def _found(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    rows = ctx.db.execute(
        select(ExpensePolicyEvaluation, ExpensePolicyRule.name, ExpenseClaimLine.notes)
        .join(
            ExpenseClaim,
            (ExpenseClaim.tenant_id == ExpensePolicyEvaluation.tenant_id)
            & (ExpenseClaim.evaluation_batch_id == ExpensePolicyEvaluation.batch_id),
        )
        .outerjoin(
            ExpensePolicyRule,
            (ExpensePolicyRule.tenant_id == ExpensePolicyEvaluation.tenant_id)
            & (ExpensePolicyRule.id == ExpensePolicyEvaluation.rule_id),
        )
        .outerjoin(
            ExpenseClaimLine,
            (ExpenseClaimLine.tenant_id == ExpensePolicyEvaluation.tenant_id)
            & (ExpenseClaimLine.id == ExpensePolicyEvaluation.claim_line_id),
        )
        .where(
            ExpenseClaim.tenant_id == ctx.tenant_id,
            ExpenseClaim.id == UUID(record_id),
            ExpensePolicyEvaluation.result != EvaluationResult.PASSED,
        )
        .order_by(ExpensePolicyEvaluation.id)
        .limit(limit)
        .offset(offset)
    )
    out = []
    for row, rule, why in rows:
        badge, tone = _BADGE[EvaluationResult(row.result)]
        text = rule or _SAID.get(row.reason_code, row.reason_code)
        if row.limit_amount is not None:
            text = f"{text}: {row.actual_amount:,.2f} of {row.limit_amount:,.2f}"
        if why and row.result == EvaluationResult.WARNING:
            text = f"{text}. {why}"
        out.append(Entry(str(row.id), row.evaluated_at, "", text, badge, tone))
    return out


LIMITS: Final = EntriesSection(
    "limits",
    LocalizedText("expenses.section.limits", "Limits"),
    _found,
)


def _chain(
    model: type[ExpenseClaim] | type[CashAdvance],
) -> Callable[..., list[Entry]]:
    """Both approvals of a claim or advance: the step, who, and when."""

    def found(
        ctx: ListContext, record_id: str, *, limit: int, offset: int
    ) -> list[Entry]:
        item = ctx.db.get(model, UUID(record_id))
        if item is None or item.tenant_id != ctx.tenant_id:
            return []
        declaration = CLAIM_PROCESS if model is ExpenseClaim else ADVANCE_PROCESS
        undecided = offset == 0 and item.status in ("draft", "submitted")
        if item.approval_run_id is None:
            if not undecided:
                return []
            return switched_off.said(ctx.db, ctx.tenant_id, declaration, ())
        rows = approval_steps(
            ctx.db,
            tenant_id=ctx.tenant_id,
            run_id=item.approval_run_id,
            limit=limit,
            offset=offset,
        )
        people = {
            UUID(x.ref)
            for step in rows
            for x in step.assignees
            if x.kind is WhoKind.PERSON
        } | {step.completed_by for step in rows if step.completed_by}
        names = dict(
            ctx.db.execute(
                select(Party.id, Party.display_name).where(
                    Party.tenant_id == ctx.tenant_id, Party.id.in_(people)
                )
            ).all()
        )
        stuck = {
            one.position: one.reason
            for one in stuck_steps(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declarations={declaration.code: declaration},
                people=KernelPeople(ctx.db, ctx.tenant_id),
                run_id=item.approval_run_id,
            )
        }
        out = []
        if undecided:
            asked_now = [
                names.get(UUID(x.ref), "") if x.kind is WhoKind.PERSON else x.ref
                for step in rows
                if step.state == "open"
                for x in step.assignees
            ]
            out = switched_off.said(ctx.db, ctx.tenant_id, declaration, asked_now)
        for step in rows:
            asked = ", ".join(
                names.get(UUID(x.ref), "") if x.kind is WhoKind.PERSON else x.ref
                for x in step.assignees
            )
            who = names.get(step.completed_by, "") if step.completed_by else asked
            badge, tone = _STEP.get(step.state, (step.state, "neutral"))
            label = step.label
            if step.position in stuck:
                badge, tone = "Nobody can approve", "negative"
                if stuck[step.position]:
                    label = f"{label}: {stuck[step.position]}"
            elif step.state == "waiting" and not step.assignees:
                label = f"{label}: {step.note}" if step.note else label
            out.append(
                Entry(
                    str(step.id),
                    step.completed_at or step.sent_at,
                    who,
                    label,
                    badge,
                    tone,
                )
            )
        return out

    return found


_STEP: Final = {
    "waiting": ("Next", "neutral"),
    "open": ("Waiting", "warning"),
    "done": ("Done", "positive"),
    "skipped": ("Not asked", "neutral"),
}
_APPROVALS: Final = LocalizedText("expenses.section.approvals", "Approvals")
CLAIM_APPROVALS: Final = EntriesSection("approvals", _APPROVALS, _chain(ExpenseClaim))
ADVANCE_APPROVALS: Final = EntriesSection("approvals", _APPROVALS, _chain(CashAdvance))

__all__ = ["ADVANCE_APPROVALS", "CLAIM_APPROVALS", "LIMITS"]
