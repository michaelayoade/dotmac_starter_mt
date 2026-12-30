"""A status of a claim, an advance or a policy moves by a command of expenses
and no other way: the kernel refuses every other write of it. One press is one
command, whatever it moves, so its locks are taken together."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import person_asking, running_job, signed_in_person
from dotmac_kernel.commands import (
    Command,
    Ground,
    Key,
    Locked,
    Move,
    run_command,
)
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.signed_in import STAFF
from sqlalchemy.orm import Session

from dotmac_expenses.contracts import NotPermitted

CLEARANCE: Final = "approvals.clearance"

#: The command of each step, and what the history calls it.
STEPS: Final = {
    "expenses.step_claim_submitted": "Claim handed in",
    "expenses.step_claim_cancelled": "Claim cancelled",
    "expenses.step_claim_reopened": "Claim reopened",
    "expenses.step_claim_approval_withdrawn": "Approval of a claim taken back",
    "expenses.step_claim_approved": "Claim approved",
    "expenses.step_claim_rejected": "Claim rejected",
    "expenses.step_claim_returned": "Claim sent back",
    "expenses.step_advance_approved": "Advance approved",
    "expenses.step_advance_rejected": "Advance rejected",
    "expenses.step_advance_returned": "Advance sent back",
    "expenses.step_advance_submitted": "Advance handed in",
    "expenses.step_advance_cancelled": "Advance cancelled",
    "expenses.step_advance_paid_out": "Advance paid out",
    "expenses.step_advance_payment_taken_back": "Payment of an advance taken back",
    "expenses.step_advance_settled": "Advance used up",
    "expenses.step_advance_reopened": "Advance has money left again",
    "expenses.step_policy_published": "Policy published",
    "expenses.step_policy_retired": "Policy retired",
    "expenses.step_booked": "Money booked",
    "expenses.step_card_active": "Card in use again",
    "expenses.step_card_line": "Card line settled",
    "expenses.step_card_blocked": "Card blocked",
    "expenses.step_card_ended": "Card ended",
}


@dataclass(frozen=True, slots=True)
class Proof:
    """A finished approval run, the ground on which the step runs for a voter
    or a job that holds no right of expenses (``approvals.clearance``)."""

    run_id: UUID
    #: Works the content out from the record as it is when the command has
    #: locked it, for approvals to compare with what the run was asked about.
    content: Callable[[], str]
    #: The command name the run was started for.
    command: str
    #: For a step that records a refusal, how the run ended: ``rejected`` or
    #: ``sent_back``. Empty: it was approved.
    refused: str = ""
    #: Who proves it: an approval run, or the job acting for another application
    #: (``claim_ground``), whose ``run_id`` is the claim.
    ground: str = CLEARANCE


@dataclass(frozen=True, slots=True)
class Step:
    row: Any
    #: The status it ends in; None: it stays (`kept`).
    to: Any
    #: A key of `STEPS`, without the ``expenses.step_``.
    name: str
    #: The right the person needs; asked for the first step of a press.
    right: str
    #: Set in the same write as the status.
    fields: Mapping[str, Any] = field(default_factory=dict)
    proof: Proof | None = None
    #: ``(model, action)`` of the person's own action that does this: from their
    #: own records it is asked under their own right, not the staff's.
    own: tuple[type, str] | None = None


def kept(row: Any, right: str, own: tuple[type, str] | None = None) -> Step:
    """A press that books money on ``row`` and leaves its status."""
    return Step(row, None, "booked", right, own=own)


@dataclass(frozen=True, slots=True)
class _Said:
    record_id: UUID
    moves: tuple[tuple[str, str], ...]


def _text(status: Any) -> str:
    return str(getattr(status, "value", status))


def _right(db: Session, step: Step) -> str:
    person: Any = signed_in_person(db)
    if step.own is None or getattr(person, "audience", None) != OWN:
        return step.right
    model, action = step.own
    return str(model.__kind__.audience_right(OWN, action))  # type: ignore[attr-defined]


def command_of(
    db: Session, steps: Sequence[Step], *, then: bool = False
) -> tuple[Command, _Said]:
    """One command for these steps; the first is the record it answers about.
    ``then``: its caller books after it."""
    from dotmac_expenses.manifest import module

    db.flush()
    held = [
        (type(s.row), s.row.id, _text(s.row.status), s, s.row.tenant_id) for s in steps
    ]
    model, record_id, before, first, _tenant = held[0]

    def find(_db: Session, _tenant_id: UUID, _value: Any) -> Mapping[type, list[UUID]]:
        found: dict[type, list[UUID]] = {}
        for kind, row_id, *_ in held:
            found.setdefault(kind, []).append(row_id)
        return found

    def rule(locked: Locked, value: Any, now: datetime) -> Sequence[Any]:
        for kind, row_id, was, step, _ in held:
            row = next(r for r in locked.all(kind) if r.id == row_id)
            if _text(row.status) != was:
                raise ConflictError(
                    "The records changed while this was asked. Try again.",
                    code="record_changed",
                )
            for name, given in step.fields.items():
                setattr(row, name, given)
            if step.to is not None:
                row.status = step.to
        return ()

    name = f"expenses.step_{first.name}"
    proof = first.proof
    ground: dict[str, Any] = {}
    if proof is not None:
        ground = {
            "grounds": (proof.ground,),
            "ground_content": lambda _locked, _value: proof.content(),
            "ground_for": proof.command,
            "ground_refused": proof.refused,
        }
    command = Command(
        name=name,
        module=module,
        permission=_right(db, first),
        action=name,
        record=model,
        find=find,
        rule=rule,
        writes=tuple({kind: None for kind, *_ in held}),
        stamp=lambda _row: (None, None),
        move=Move(
            record_id=lambda value: value.record_id,
            end=None if first.to is None else _text(first.to),
            from_states=(before,),
        ),
        then=then,
        **ground,
    )
    said = _Said(
        record_id,
        tuple((str(row_id), _text(step.to)) for _, row_id, _, step, _ in held),
    )
    return command, said


def run(
    db: Session,
    tenant_id: UUID,
    steps: Sequence[Step],
    *,
    then: Callable[[], None] | None = None,
) -> None:
    """Move them now, as the signed-in person. Nothing to move: nothing done.

    ``then``: the press's entries in the books. The ledger takes them only
    inside a command; refused, the statuses are undone with them."""
    # one step for one record: the last said stands
    steps = tuple({s.row.id: s for s in steps}.values())
    if not steps:
        if then is not None:
            raise ValueError("an entry needs a press: add `kept`")
        return
    # one press asks one right and stands on one ground: the first step's
    if any(s.proof is not None for s in steps[1:]):
        raise ValueError("only the first step of a press stands on a ground")
    job = running_job()
    actor = person_asking(db) or job
    if actor is None:
        raise NotPermitted("sign in to do this")
    command, said = command_of(db, steps, then=then is not None)
    ctx = ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=None,
        actor_id=actor,
        now=datetime.now(UTC),
        audience=STAFF,
    )
    proof = steps[0].proof
    run_command(
        ctx,
        command,
        said,
        Key("job" if job else "form", uuid4().hex),
        ground=None if proof is None else Ground(proof.ground, proof.run_id),
        then=then,
    )


__all__ = ["STEPS", "Proof", "Step", "command_of", "kept", "run"]
