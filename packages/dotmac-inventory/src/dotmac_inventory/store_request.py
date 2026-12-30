"""The request to another application's store: who sees it, what a save fills
in and refuses, and when it may be sent.

A request says what was asked and nothing more. Nothing here moves stock, buys
or reserves; what became of it is heard from the other application.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.contributions import ContributionError, Partner, active_contributions
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.person_now import person_now
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import event, inspect, or_, select
from sqlalchemy.orm import Session

from dotmac_inventory import store_request_port
from dotmac_inventory.models import (
    STORE_APPROVE,
    STORE_READ_ALL,
    OtherStock,
    OtherStockRow,
    StoreRequest,
    StoreRequestLine,
    StoreRequestSort,
    StoreRequestStatus,
)
from dotmac_inventory.settings import (
    STORE_APPROVE_BUY,
    STORE_APPROVE_MATERIAL,
    STORE_USUAL,
)

#: ``Partner``s whose target has ``of(person_id)``: the job field it answers
#: for and a select of the ids of that person's own (a visit they are on, a
#: ticket or task assigned to them). None added: nobody has a job of their own.
OWN_JOBS_POINT: Final = "inventory.own_jobs"
JOBS: Final = ("visit_id", "ticket_id", "task_id", "project_id")

_NOTHING_ASKED: Final = "Add a line."
_NO_JOB: Final = "Say which job it is for."
_NOT_YOURS: Final = (
    "This is not a job of yours. Somebody who sees all requests asks for it."
)


def _jobs_of(person_id: UUID) -> dict[str, Any]:
    """Job field to a select of the ids of that person's own."""
    try:
        added = active_contributions(OWN_JOBS_POINT)
    except ContributionError:  # nothing composed
        return {}
    out: dict[str, Any] = {}
    for entry in added:
        if isinstance(entry, Partner):
            target: Any = entry.target
            found = target.of(person_id)
            if found is not None:  # left out after a fault
                out[found[0]] = found[1]
    return out


def own(viewer: Viewer) -> Any:
    """The requests a person without "read all" sees: the ones they made, those
    of a job of their own and, for who approves, those that wait."""
    mine = [StoreRequest.asked_by_ref == str(viewer.person_id)]
    mine += [
        getattr(StoreRequest, name).in_(found)
        for name, found in _jobs_of(viewer.person_id).items()
    ]
    if viewer.holds(STORE_APPROVE):
        mine.append(StoreRequest.status == StoreRequestStatus.WAITING)
    return select(StoreRequest.id).where(or_(*mine))


def checked(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Asking for somebody else's job needs "read all": every job the request
    names is one's own."""
    named = [name for name in JOBS if values.get(name)]
    if not named or ctx.can(STORE_READ_ALL):
        return
    person: Any = signed_in_person(ctx.db)
    theirs = {} if person is None else _jobs_of(person.id)
    for name in named:
        found = theirs.get(name)
        if found is None or not ctx.db.scalar(
            found.where(found.selected_columns[0] == values[name]).limit(1)
        ):
            raise BadRequestError(_NOT_YOURS)


def offered(ctx: ListContext) -> bool:
    """Asking is offered only while some application's answers are read."""
    return bool(store_request_port.answering(ctx.db, ctx.tenant_id))


def asked_of(ctx: Any, record_id: UUID) -> list[Suggestion]:
    return [
        Suggestion(name, name)
        for name in sorted(store_request_port.answering(ctx.db, ctx.tenant_id))
    ]


def stores(db: Session, tenant_id: UUID, application: str = "") -> dict[str, str]:
    """Code to name of the stores that occur in the copied stock list, of one
    application where it is named."""
    where = [
        OtherStock.tenant_id == tenant_id,
        OtherStock.place_code.is_not(None),
        OtherStock.active.is_(True),
    ]
    if application:
        where.append(OtherStock.source == application)
    found = db.execute(
        select(OtherStock.place_code, OtherStock.place_name)
        .where(*where)
        .distinct()
        .order_by(OtherStock.place_code)
    )
    return {str(code): str(name or code) for code, name in found}


def store_choices(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (code, f"{name} ({code})")
        for code, name in stores(ctx.db, ctx.tenant_id).items()
    ]


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The store is what was chosen; none chosen, the usual one (filled at the
    save)."""
    kept = dict(values)
    store = kept.pop("store", None)
    ctx.db.add(
        StoreRequest(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=StoreRequestStatus.DRAFT,
            store_code=str(store) if store else None,
            **kept,
        )
    )
    ctx.db.flush()


def choose_store(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(StoreRequest, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("The record is not there.")
    if row.status != StoreRequestStatus.DRAFT:
        raise _no("Only a draft can be changed.")
    if not may_touch(ctx.db, row, str(ctx.actor_id)):
        raise _no("Somebody else asked for this.")
    chosen = str(values.get("store") or "")
    usual = ""
    if row.asks_for != StoreRequestSort.BUY:
        usual = str(resolve(ctx.db, STORE_USUAL, tenant_id=ctx.tenant_id) or "")
    row.store_code = chosen or usual or None
    ctx.db.flush()


def needs_approval(db: Session, tenant_id: UUID, sort: StoreRequestSort) -> bool:
    setting = (
        STORE_APPROVE_BUY if sort == StoreRequestSort.BUY else STORE_APPROVE_MATERIAL
    )
    return bool(resolve(db, setting, tenant_id=tenant_id))


def _no(words: str) -> ConflictError:
    return ConflictError(words, code="blocked")


def application_of(
    db: Session, row: StoreRequest, lines: list[Any], chosen: str = ""
) -> str:
    """The one application this goes to: the items' own, else the one that
    answers, else the one chosen. Refused with the reason otherwise."""
    answering = store_request_port.answering(db, row.tenant_id)
    ids = [line.item_row for line in lines if line.item_row is not None]
    sources = (
        set(
            db.scalars(
                select(OtherStock.source).where(
                    OtherStock.tenant_id == row.tenant_id, OtherStock.id.in_(ids)
                )
            )
        )
        if ids
        else set()
    )
    if len(sources) > 1:
        raise _no("The items are of two applications: one request for each.")
    wanted = next(iter(sources), chosen or row.application or "")
    if chosen and chosen != wanted:
        raise _no(f"These items are {wanted}'s: ask {wanted}.")
    if not wanted and len(answering) == 1:
        wanted = next(iter(answering))
    if wanted not in answering:
        if wanted:
            raise _no(f"{wanted} answers no requests now.")
        if not answering:
            raise _no("No application answers requests now.")
        raise _no(f"Say which is asked: {', '.join(sorted(answering))}.")
    return wanted


def why_not_sent(db: Session, row: StoreRequest, lines: list[Any]) -> str | None:
    """What is missing before it can go, in one sentence."""
    if not any(getattr(row, name) for name in JOBS):
        return _NO_JOB
    if not lines:
        return _NOTHING_ASKED
    if row.asks_for == StoreRequestSort.MATERIAL:
        if any(line.item_row is None for line in lines):
            return "Material is asked by an item of their list."
        if not row.store_code:
            return "Say which store is asked."
    return None


def why_not_store(db: Session, row: StoreRequest, application: str) -> str | None:
    """The store chosen is one of the asked application's."""
    if row.store_code and row.store_code not in stores(db, row.tenant_id, application):
        return f"{application} has no store {row.store_code}: choose one of theirs."
    return None


def may_touch(db: Session, row: StoreRequest, actor_id: str) -> bool:
    """One's own, or somebody else's by who sees all."""
    if row.asked_by_ref == actor_id:
        return True
    try:
        person = person_now(db, row.tenant_id, UUID(actor_id), STAFF)
    except ValueError:  # a job, not a person
        return False
    return person is not None and (
        person.all_permissions or STORE_READ_ALL in person.permissions
    )


def _request_of(db: Session, line: StoreRequestLine) -> Any:
    found = db.get(StoreRequest, line.request)
    if found is not None:
        return found
    # made in this same save
    return next(
        (x for x in db.new if isinstance(x, StoreRequest) and x.id == line.request),
        None,
    )


def _unit_of(db: Session, line: StoreRequestLine) -> None:
    if line.item_row is None:
        parent = _request_of(db, line)
        if parent is None or parent.asks_for != StoreRequestSort.BUY:
            raise BadRequestError("Material is asked by an item of their list.")
        if not (line.words or "").strip() or not (line.unit or "").strip():
            raise BadRequestError("Say what it is and its unit.")
        line.code, line.item_name = None, line.words
        return
    found = db.get(OtherStock, line.item_row)
    if (
        found is None
        or found.tenant_id != line.tenant_id
        or found.what != OtherStockRow.ITEM
    ):
        raise NotFoundError("That item is not in their list.")
    if not found.active:
        raise BadRequestError(f"{found.name} is no longer in use there.")
    typed = (line.unit or "").strip()
    if typed and typed != found.unit:
        raise BadRequestError(f"{found.name} is counted in {found.unit} there.")
    line.code, line.item_name, line.unit = found.sku, found.name, found.unit


#: What a request and a line say: changed by whose request it is.
_REQUEST_SAYS: Final = (
    "asks_for",
    *JOBS,
    "store_code",
    "needed_by",
    "priority",
    "what_for",
)
_LINE_SAYS: Final = ("request", "item_row", "words", "unit", "quantity", "note")


def _changed(row: Any, names: tuple[str, ...]) -> bool:
    return any(inspect(row).attrs[name].history.has_changes() for name in names)


def _own_drafts_only(session: Session, person_id: UUID) -> None:
    """Somebody on the same job sees a draft, and must not change what is then
    sent in the asker's name: the form, and a line added, changed or removed."""
    for row in (*session.new, *session.dirty, *session.deleted):
        if isinstance(row, StoreRequestLine):
            if row in session.dirty and not _changed(row, _LINE_SAYS):
                continue
            of = _request_of(session, row)
        elif isinstance(row, StoreRequest) and row in session.dirty:
            if not _changed(row, _REQUEST_SAYS):
                continue
            of = row
        else:
            continue
        if of is not None and not may_touch(session, of, str(person_id)):
            raise _no("Somebody else asked for this.")


@event.listens_for(Session, "before_flush")
def _filled(session: Session, flush_context: object, instances: object) -> None:
    person: Any = signed_in_person(session)
    with session.no_autoflush:
        for row in list(session.new):
            if isinstance(row, StoreRequest):
                if person is not None:
                    row.asked_by_ref = str(person.id)
                # something to buy needs no store: none is filled in
                if not row.store_code and row.asks_for != StoreRequestSort.BUY:
                    usual = resolve(session, STORE_USUAL, tenant_id=row.tenant_id)
                    row.store_code = str(usual or "") or None
        if person is not None:
            _own_drafts_only(session, person.id)
        for row in (*session.new, *session.dirty):
            if isinstance(row, StoreRequestLine) and (
                row in session.new
                or any(
                    inspect(row).attrs[name].history.has_changes()
                    for name in ("item_row", "words", "unit")
                )
            ):
                _unit_of(session, row)


__all__ = [
    "JOBS",
    "OWN_JOBS_POINT",
    "application_of",
    "asked_of",
    "checked",
    "choose_store",
    "create",
    "may_touch",
    "needs_approval",
    "offered",
    "own",
    "store_choices",
    "stores",
    "why_not_sent",
    "why_not_store",
]
