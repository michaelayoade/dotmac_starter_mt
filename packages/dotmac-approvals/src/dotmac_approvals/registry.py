"""The processes an application runs, as their owning modules declare them.

A module contributes one `RegisteredProcess` per kind of item to
`approvals.processes`. Its `decide` records the vote and then does whatever the
vote settles; this module never acts on an item itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.money import currency
from dotmac_kernel.page_addresses import expect_page
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy.orm import Session

from dotmac_approvals import processes
from dotmac_approvals.contracts import (
    ApprovalError,
    ContentChanged,
    DecisionAction,
    OlderVersion,
)
from dotmac_approvals.process_contracts import (
    People,
    ProcessDeclaration,
    RunRefused,
    Shown,
)

PROCESS_POINT = "approvals.processes"
LINE_MANAGER_POINT = "approvals.line_managers"


class LoweringRefused(ApprovalError):
    """The amounts given with an approval can't be taken."""


@dataclass(frozen=True, slots=True)
class LowerableLine:
    """One line an approver may lower: what was asked, and what is allowed now."""

    line_id: str
    label: str
    currency: str
    claimed: Decimal
    allowed: Decimal


@dataclass(frozen=True, slots=True)
class Lowered:
    """What an approver gave for one line, and what they were looking at."""

    line_id: str
    amount: Decimal
    reason: str
    seen: Decimal


#: ``(db, tenant_id, subject_id, lock)``: the lines of the item; with ``lock``
#: they are held until the save ends.
LinesOf = Callable[[Session, UUID, str, bool], Sequence[LowerableLine]]

#: Told after amounts were lowered:
#: ``(db, tenant_id, run_id, step position, actor, words)``.
Teller = Callable[[Session, UUID, UUID, int, UUID, str], object]

_TELLERS: list[Teller] = []


def install_lowering_teller(teller: Teller) -> None:
    if teller not in _TELLERS:
        _TELLERS.append(teller)


@dataclass(frozen=True, slots=True)
class Ballot:
    """One person's answer to one step of one item."""

    tenant_id: UUID
    subject_id: str
    shown: Shown
    actor_id: UUID
    vote: DecisionAction
    reason: str | None
    on_behalf_of: UUID | None
    #: With an approval only. The owner is given the lines that go down.
    lowered: tuple[Lowered, ...] = ()


@dataclass(frozen=True, slots=True)
class Completion:
    """One person saying the current task step of one item is done."""

    tenant_id: UUID
    subject_id: str
    shown: Shown
    actor_id: UUID
    note: str | None


@dataclass(frozen=True, slots=True)
class Cancellation:
    """Ending one item: its submitter, or (``managed``) somebody who manages
    other people's items."""

    tenant_id: UUID
    run_id: UUID
    subject_id: str
    actor_id: UUID
    reason: str
    managed: bool


Decide = Callable[[Session, ProcessDeclaration, Ballot, People], object]
Complete = Callable[[Session, ProcessDeclaration, Completion, People], object]
Cancel = Callable[[Session, ProcessDeclaration, Cancellation, People], object]
#: ``(db, tenant_id, subject_id, run_id)``: the content the record waits with on
#: exactly this round, or None where it waits on it no longer.
Stands = Callable[[Session, UUID, str, UUID], str | None]


@dataclass(frozen=True, slots=True)
class RegisteredProcess:
    code: str
    declaration: ProcessDeclaration
    decide: Decide
    #: The owner's own steps. Without one, the screens do not offer that act.
    complete: Complete | None = None
    cancel: Cancel | None = None
    #: ``(db, tenant_id, subject_id) -> ((label, text), ...)``: what the owner's
    #: record says about why, shown on the decision screen and nowhere else.
    explain: Callable[[Session, UUID, str], tuple[tuple[str, str], ...]] | None = None
    #: The record kind being approved, where its person may write privately
    #: (``shown_to(private=...)``). Shown only to who decides it now.
    record: type | None = None
    #: Where an approver may allow less than was asked, line by line. The
    #: owner's ``decide`` then takes ``ballot.lowered``. What is sealed stays
    #: what was asked.
    lowerable: LinesOf | None = None
    #: The votes this owner takes. The screens offer no other, and `decide`
    #: refuses one.
    votes: tuple[DecisionAction, ...] = (
        DecisionAction.APPROVE,
        DecisionAction.REJECT,
    )
    #: Carries out a send-back: the item goes back to its maker, who corrects it
    #: and hands it in again. Given exactly where `votes` has it.
    send_back: Decide | None = None
    #: What a vote is compared with, and what ends a round its record left.
    stands: Stands = field(kw_only=True)
    #: ``(model, column holding the subject's id)``: a change of one of these is
    #: when `stands` is asked again of the open rounds (`rounds`).
    watched: tuple[tuple[type, str], ...] = field(kw_only=True)
    #: The record can be changed while its round is open and be asked again, so
    #: other content ends the round too. Never where the record stands in a
    #: waiting status: it would wait with no round.
    ends_on_change: bool = False

    def __post_init__(self) -> None:
        if self.code != self.declaration.code:
            raise ValueError("a registered process carries its declaration's code")
        offered = DecisionAction.SEND_BACK in self.votes
        if offered != (self.send_back is not None):
            raise ValueError(
                f"{self.code}: a send-back is offered exactly where it is handled"
            )
        if DecisionAction.APPROVE not in self.votes:
            raise ValueError(f"{self.code}: an approval process takes an approval")
        if not callable(self.stands) or not self.watched:
            raise ValueError(
                f"{self.code}: say what its record waits with, and what changes it"
            )
        # the app refuses to start where an item would open on no page
        if self.declaration.kind or self.declaration.link:
            expect_page(kind=self.declaration.kind, link=self.declaration.link or "")


@dataclass(frozen=True, slots=True)
class LineManagerSource:
    """Who is above somebody, from the module that keeps that:
    ``line_above(db, tenant_id, person_id)``, nearest first.
    ``passed(db, tenant_id, person_id, upto)``: a request of that person was put
    to a manager (``upto``; None: none was found)."""

    code: str
    line_above: Callable[[Session, UUID, UUID], tuple[UUID, ...]]
    passed: Callable[[Session, UUID, UUID, UUID | None], None]


def registered_processes() -> Mapping[str, RegisteredProcess]:
    return {
        entry.code: entry
        for entry in active_contributions(PROCESS_POINT)
        if isinstance(entry, RegisteredProcess)
    }


def line_manager_sources() -> tuple[LineManagerSource, ...]:
    return tuple(
        entry
        for entry in active_contributions(LINE_MANAGER_POINT)
        if isinstance(entry, LineManagerSource)
    )


def decide(db: Session, *, ballot: Ballot, people: People, code: str) -> None:
    """The owner's vote-and-act, all of it or none of it."""
    process = registered_processes()[code]
    if ballot.vote not in process.votes:
        raise RunRefused(f"{code} does not take {ballot.vote}")
    handle = process.decide
    if ballot.vote is DecisionAction.SEND_BACK and process.send_back is not None:
        handle = process.send_back
    with conflict_savepoint(db):
        _as_shown(db, process, ballot.tenant_id, ballot.subject_id, ballot.shown)
        lines = _lines(db, process, ballot)
        if lines:
            ballot = replace(ballot, lowered=_changes(lines, ballot.lowered))
        handle(db, process.declaration, ballot, people)
        if lines:
            _record(db, ballot, lines)


def _as_shown(
    db: Session,
    process: RegisteredProcess,
    tenant_id: UUID,
    subject_id: str,
    shown: Shown,
) -> None:
    """A vote is for one version: the one the record still waits with."""
    now = process.stands(db, tenant_id, subject_id, shown.run_id)
    if now != shown.content_digest:
        raise OlderVersion("the record no longer waits with what was shown")


def _lines(
    db: Session, process: RegisteredProcess, ballot: Ballot
) -> dict[str, LowerableLine]:
    """The item's lines, held: the run first, then the item."""
    approving = ballot.vote is DecisionAction.APPROVE
    if not approving or process.lowerable is None:
        if ballot.lowered:
            raise LoweringRefused("amounts are lowered only when approving")
        return {}
    processes.lock_run(db, tenant_id=ballot.tenant_id, run_id=ballot.shown.run_id)
    found = process.lowerable(db, ballot.tenant_id, ballot.subject_id, True)
    return {line.line_id: line for line in found}


def _changes(
    lines: Mapping[str, LowerableLine], given: Sequence[Lowered]
) -> tuple[Lowered, ...]:
    """The lines that go down. Only down, each with its reason, not all to
    nothing; an amount that moved since it was seen is refused."""
    if len({item.line_id for item in given}) != len(given):
        raise LoweringRefused("a line is given once")
    out: list[Lowered] = []
    left = {key: line.allowed for key, line in lines.items()}
    for item in given:
        line = lines.get(item.line_id)
        if line is None:
            raise LoweringRefused("that line is not on this item")
        if item.seen != line.allowed:
            raise ContentChanged("what is allowed changed since it was shown")
        places = currency(line.currency).minor_units
        if not item.amount.is_finite() or not 0 <= item.amount <= line.allowed:
            raise LoweringRefused("from nothing up to what is allowed now")
        if item.amount != round(item.amount, places):
            raise LoweringRefused("too many decimals")
        if item.amount == line.allowed:
            continue
        if not item.reason.strip():
            raise LoweringRefused("say why a line is lowered")
        left[item.line_id] = item.amount
        out.append(replace(item, reason=item.reason.strip()[:500]))
    if out and not sum(left.values()):
        raise LoweringRefused("to approve nothing, refuse it")
    return tuple(out)


def lowered_words(lines: Sequence[Mapping[str, str | None]]) -> str:
    """What was lowered, from the lines as they are kept."""
    return "; ".join(
        f"{line['label']}: {line['currency']} {Decimal(str(line['saw'])):,.2f} to "
        f"{Decimal(str(line['allows'])):,.2f} ({line['reason']})"
        for line in lines
        if line.get("reason") is not None
    )


def _record(db: Session, ballot: Ballot, lines: Mapping[str, LowerableLine]) -> None:
    """With the decision: what the approver saw and what they allowed."""
    given = {item.line_id: item for item in ballot.lowered}
    said = []
    for key, line in lines.items():
        item = given.get(key)
        allows = line.allowed if item is None else item.amount
        said.append(
            {
                "line": key,
                "label": line.label,
                "currency": line.currency,
                "saw": str(line.allowed),
                "allows": str(allows),
                "reason": None if item is None else item.reason,
            }
        )
    processes.record_amounts(
        db,
        tenant_id=ballot.tenant_id,
        run_id=ballot.shown.run_id,
        actor_id=ballot.actor_id,
        position=ballot.shown.position,
        lines=said,
    )
    if words := lowered_words(said):
        for tell in _TELLERS:
            tell(
                db,
                ballot.tenant_id,
                ballot.shown.run_id,
                ballot.shown.position,
                ballot.actor_id,
                words,
            )


def complete(db: Session, *, task: Completion, people: People, code: str) -> None:
    """The owner's complete-and-act, all of it or none of it."""
    process = registered_processes()[code]
    if process.complete is None:
        raise RunRefused(f"{code} has no task handler")
    with conflict_savepoint(db):
        _as_shown(db, process, task.tenant_id, task.subject_id, task.shown)
        process.complete(db, process.declaration, task, people)


def cancel(db: Session, *, request: Cancellation, people: People, code: str) -> None:
    """The owner's cancel-and-act, all of it or none of it."""
    process = registered_processes()[code]
    if process.cancel is None:
        raise RunRefused(f"{code} has no cancel handler")
    with conflict_savepoint(db):
        process.cancel(db, process.declaration, request, people)
