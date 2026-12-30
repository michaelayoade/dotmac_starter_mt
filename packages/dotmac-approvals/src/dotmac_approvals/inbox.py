"""What one person sees: items waiting for them, their own, and those they
decided, and one item's history. Reads only."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.models import Party
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from dotmac_approvals.models import (
    ApprovalDecision,
    ProcessRun,
    ProcessRunStep,
)
from dotmac_approvals.process_contracts import (
    MANAGE_RUNS_PERMISSION,
    People,
    ProcessDeclaration,
    RunView,
    StepKind,
    WaitingItem,
)
from dotmac_approvals.processes import get_run, waiting_for


@dataclass(frozen=True, slots=True)
class Item:
    run: RunView
    title: str
    kind: str
    submitted_at: datetime
    #: Set while this person may approve or refuse the current step.
    waiting: WaitingItem | None


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    at: datetime
    person_id: UUID | None
    action: str
    step: str | None
    reason: str | None
    on_behalf_of: UUID | None


def _title(run_title: str | None, declaration: ProcessDeclaration) -> str:
    return run_title or declaration.title or declaration.code


def _kind(declaration: ProcessDeclaration) -> str:
    return declaration.title or declaration.code


def _runs(
    tenant_id: UUID,
    person_id: UUID,
    view: str,
    declarations: Mapping[str, ProcessDeclaration],
) -> Select[Any]:
    query = select(ProcessRun).where(
        ProcessRun.tenant_id == tenant_id,
        ProcessRun.process_code.in_(list(declarations)),
    )
    if view == "all":
        return query.where(ProcessRun.state == "open")
    if view == "submitted":
        return query.where(ProcessRun.submitted_by == person_id)
    voted = (
        select(ProcessRunStep.run_id)
        .join(
            ApprovalDecision,
            ApprovalDecision.request_id == ProcessRunStep.request_id,
        )
        .where(
            ProcessRunStep.tenant_id == tenant_id,
            ApprovalDecision.tenant_id == tenant_id,
            ApprovalDecision.actor_id == person_id,
        )
    )
    return query.where(ProcessRun.id.in_(voted))


def _count(db: Session, query: Select[Any]) -> int:
    return db.scalar(select(func.count()).select_from(query.subquery())) or 0


#: What a page of runs may be ordered by, beside the time it was submitted.
_ORDERS = ("title", "kind", "submitted_by", "status")


def page_runs(
    db: Session,
    *,
    tenant_id: UUID,
    person_id: UUID,
    view: str,
    search: str,
    sort_by: str,
    descending: bool,
    offset: int,
    limit: int,
    declarations: Mapping[str, ProcessDeclaration],
) -> tuple[tuple[UUID, ...], int]:
    """One page of the ids of a view (submitted, decided or all open), with how
    many there are. The search finds the title, the kind and the submitter."""
    query = _runs(tenant_id, person_id, view, declarations)
    needle = search.strip().casefold()
    if needle:
        pattern = (
            "%"
            + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "%"
        )
        kinds = [
            code
            for code, declaration in declarations.items()
            if needle in _kind(declaration).casefold()
        ]
        named = select(Party.id).where(
            Party.tenant_id == tenant_id,
            Party.display_name.ilike(pattern, escape="\\"),
        )
        query = query.where(
            or_(
                ProcessRun.title.ilike(pattern, escape="\\"),
                ProcessRun.process_code.in_(kinds),
                ProcessRun.submitted_by.in_(named),
            )
        )
    total = _count(db, query)
    orders: dict[str, Any] = {
        "title": ProcessRun.title,
        "kind": ProcessRun.process_code,
        "status": ProcessRun.state,
        "submitted_by": select(Party.display_name)
        .where(
            Party.tenant_id == tenant_id,
            Party.id == ProcessRun.submitted_by,
        )
        .scalar_subquery(),
    }
    order = orders.get(sort_by, ProcessRun.created_at)
    found = db.scalars(
        query.with_only_columns(ProcessRun.id)
        .order_by(order.desc() if descending else order.asc(), ProcessRun.id)
        .offset(offset)
        .limit(limit)
    )
    return tuple(found), total


def _names(db: Session, tenant_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    rows = db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == tenant_id, Party.id.in_(ids)
        )
    ).all()
    return dict(rows)  # type: ignore[arg-type]


def person_names(db: Session, *, tenant_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
    return _names(db, tenant_id, ids)


def get_item(
    db: Session,
    *,
    tenant_id: UUID,
    person_id: UUID,
    run_id: UUID,
    declarations: Mapping[str, ProcessDeclaration],
    people: People,
) -> Item | None:
    """One item, only for somebody it concerns: it waits for them, they submitted
    it or are named on it, they decided on it, or they manage runs. Anybody else
    is told there is no such item."""
    run = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.id == run_id,
            ProcessRun.process_code.in_(list(declarations)),
        )
    ).one_or_none()
    if run is None:
        return None
    waiting = next(
        (
            item
            for item in waiting_for(
                db,
                tenant_id=tenant_id,
                person_id=person_id,
                declarations=declarations,
                people=people,
            )
            if item.run_id == run_id and item.kind == StepKind.APPROVAL
        ),
        None,
    )
    concerned = (
        waiting is not None
        or run.submitted_by == person_id
        or str(person_id) in run.own_people
        or db.scalar(
            _runs(tenant_id, person_id, "decided", declarations)
            .where(ProcessRun.id == run_id)
            .with_only_columns(ProcessRun.id)
        )
        is not None
        or people.holds(person_id, MANAGE_RUNS_PERMISSION)
    )
    if not concerned:
        return None
    declaration = declarations[run.process_code]
    return Item(
        run=get_run(db, tenant_id=tenant_id, run_id=run_id),
        title=_title(run.title, declaration),
        kind=_kind(declaration),
        submitted_at=run.created_at,
        waiting=waiting,
    )


def run_history(
    db: Session, *, tenant_id: UUID, run_id: UUID
) -> tuple[HistoryEntry, ...]:
    """Submission, every vote and finished task, and the end of the run, oldest
    first. Call `get_item` first: it says who may see the item."""
    run = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id, ProcessRun.id == run_id
        )
    ).one_or_none()
    if run is None:
        return ()
    steps = db.scalars(
        select(ProcessRunStep).where(
            ProcessRunStep.tenant_id == tenant_id, ProcessRunStep.run_id == run_id
        )
    ).all()
    by_request = {s.request_id: s for s in steps if s.request_id is not None}
    entries = [
        HistoryEntry(run.created_at, run.submitted_by, "submitted", None, None, None)
    ]
    for vote in db.scalars(
        select(ApprovalDecision).where(
            ApprovalDecision.tenant_id == tenant_id,
            ApprovalDecision.request_id.in_(list(by_request)),
        )
    ):
        entries.append(
            HistoryEntry(
                vote.decided_at,
                vote.actor_id,
                vote.action,
                by_request[vote.request_id].label,
                vote.comment,
                vote.delegated_from,
            )
        )
    for step in steps:
        if step.kind == StepKind.TASK and step.completed_at is not None:
            entries.append(
                HistoryEntry(
                    step.completed_at,
                    step.completed_by,
                    "completed",
                    step.label,
                    step.note,
                    None,
                )
            )
    if run.state == "cancelled" and run.completed_at is not None:
        entries.append(
            HistoryEntry(
                run.completed_at, None, "cancelled", None, run.outcome_reason, None
            )
        )
    return tuple(sorted(entries, key=lambda entry: entry.at))
