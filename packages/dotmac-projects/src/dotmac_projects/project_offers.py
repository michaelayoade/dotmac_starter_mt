"""A project another application keeps, and what a person does with it here.
Nothing is made of it until somebody says whether it is new or one already kept,
and a later change is taken by somebody too. That application writes it."""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.commands import ALREADY_DONE, DONE, Key
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    choice,
    day,
    kept,
    kind,
    link,
    moved_by_facts,
    reference,
    text,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import String, UniqueConstraint, Uuid, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.orm.attributes import get_history

from dotmac_projects.models import SCHEMA, Project
from dotmac_projects.records import make_project

#: The integrator's list of one project here and there.
KIND: Final = "project"


@dataclass(frozen=True, slots=True)
class Integrator:
    """What an offer asks of the integrator, given by ``project_feed`` where the
    two are composed. Nothing else here knows it."""

    #: ``(ctx, installation_id, own_id, other_id)`` -> False where that project
    #: there is another one here already.
    link: Callable[[Any, UUID, str, str], bool]
    #: ``(ctx, installation_id, own_id, reason)`` -> "", "not_permitted" or
    #: "no_connection".
    correct: Callable[[Any, UUID, str, str], str]
    #: ``(db, tenant_id, installation_ids)`` -> each connection's name.
    names: Callable[[Any, UUID, list[UUID]], Mapping[UUID, str]]


_INTEGRATOR: list[Integrator] = []


def install_integrator(integrator: Integrator) -> None:
    _INTEGRATOR[:] = [integrator]


class OfferStanding(enum.StrEnum):
    WAITING = "waiting"
    ACCEPTED = "accepted"
    CHANGED = "changed"


_HERE_MODULE: Final = "dotmac_projects.project_offers:"


class ProjectOffer(Record):
    __tablename__ = "project_offers"
    __kind__ = kind(
        "project_offer",
        "Project from another system",
        read="projects.project_offer.read",
        change="projects.project_offer.change",
        lifecycle=moved_by_facts(
            "standing",
            "waiting, taken or changed: set by its actions and by what arrives",
            start=OfferStanding.WAITING,
            moves={
                # "It is this project" matches and leaves the change to be taken
                OfferStanding.WAITING: (OfferStanding.ACCEPTED, OfferStanding.CHANGED),
                OfferStanding.ACCEPTED: (OfferStanding.CHANGED, OfferStanding.WAITING),
                OfferStanding.CHANGED: (OfferStanding.ACCEPTED, OfferStanding.WAITING),
            },
            movers={
                OfferStanding.ACCEPTED: (
                    f"{_HERE_MODULE}_link",
                    f"{_HERE_MODULE}take_change",
                ),
                OfferStanding.CHANGED: (
                    f"{_HERE_MODULE}take_known",
                    "dotmac_projects.project_feed:take",
                ),
                OfferStanding.WAITING: (f"{_HERE_MODULE}undo",),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_project_offers_sender",
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    number: Mapped[str | None] = text("Number", 40, uses=Use.LIST | Use.SEARCH)
    name: Mapped[str] = text("Name", 200, uses=Use.LIST | Use.SEARCH)
    status: Mapped[str | None] = text("Status there", 24, uses=Use.LIST | Use.FILTER)
    starts_on: Mapped[date | None] = day("Starts", uses=Use.LIST)
    due_on: Mapped[date | None] = day("Due", uses=Use.LIST)
    completed_on: Mapped[date | None] = day("Completed", uses=Use.LIST)
    standing: Mapped[OfferStanding] = choice(
        "Standing",
        OfferStanding,
        default=OfferStanding.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    project_id: Mapped[UUID | None] = link("project", "Project here", uses=Use.LIST)


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"projects.offer.{name}", said)


_GONE = _words("gone", "Already dealt with")
_NUMBER = _words("number", "That number is used here: choose It is this project")
_TAKEN = _words("taken", "That project is already another one there")
_NOT_YOURS = _words("not_yours", "You can't change projects")
_REASON = _words("reason", "Say why the match is wrong")
_LONG = _words("long", "Say why in 240 characters at most")
_NO_CONNECTION = _words("no_connection", "That connection can't be corrected now")
_NOT_UNDONE = _words("not_undone", "You can't correct matches between systems")
_STATUS = _words("status", "Its status there can't be reached from the status here")
_RIGHT: Final = "projects.project_offer.change"
#: Taking an offer changes the projects too.
_PROJECTS: Final = "projects.project.change"


def _offer(ctx: ListContext, record_id: Any, *standings: OfferStanding) -> ProjectOffer:
    if not ctx.can(_PROJECTS):
        raise ActionRefused(_NOT_YOURS)
    offer = ctx.db.get(ProjectOffer, record_id, with_for_update=True)
    if (
        offer is None
        or offer.tenant_id != ctx.tenant_id
        or offer.standing not in standings
    ):
        raise ActionRefused(_GONE)
    return offer


def _project(ctx: ListContext, project_id: Any) -> Any:
    row = ctx.db.get(Project, project_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return row


#: What a received project gets from the other application: written there, and
#: not by hand here. What this application adds to it stays its own.
RECEIVED: Final = ("code", "name", "status", "starts_at", "due_at", "completed_at")
_TAKING: Final = "projects.taking_received"
_HERE: Final = "The other application writes this: its number, name, status and days"
#: The declared steps that reach a status from a running one, in order.
_MOVES: Final = {
    "active": ("start",),
    "on_hold": ("start", "hold"),
    "completed": ("complete",),
    "canceled": ("cancel",),
}


def received(db: Session, tenant_id: UUID, project_id: UUID) -> bool:
    """Is this project one another application writes?"""
    with db.no_autoflush:
        found = db.scalar(
            select(ProjectOffer.id)
            .where(
                ProjectOffer.tenant_id == tenant_id,
                ProjectOffer.project_id == project_id,
            )
            .limit(1)
        )
    return found is not None


def matched(db: Session, tenant_id: UUID) -> set[UUID]:
    """The projects here that another application writes."""
    found = db.scalars(
        select(ProjectOffer.project_id).where(
            ProjectOffer.tenant_id == tenant_id,
            ProjectOffer.project_id.is_not(None),
        )
    )
    return {one for one in found if one is not None}


def kept_by(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, str]:
    """For a project another application writes: that application's connection."""
    found = db.execute(
        select(ProjectOffer.project_id, ProjectOffer.installation_id).where(
            ProjectOffer.tenant_id == scope.tenant_id,
            ProjectOffer.project_id.in_(list(ids)),
        )
    ).all()
    if not found:
        return {}
    names: Mapping[UUID, str] = {}
    if _INTEGRATOR:
        names = _INTEGRATOR[0].names(db, scope.tenant_id, [row[1] for row in found])
    return {
        project: names.get(other, "Another application") for project, other in found
    }


@event.listens_for(Session, "before_flush")
def _one_writer(session: Session, context: object, instances: object) -> None:
    """Every road through the program: forms, the API, imports, rules, steps."""
    if session.info.get(_TAKING):
        return
    for row in session.dirty:
        if not isinstance(row, Project):
            continue
        changed = any(get_history(row, name).has_changes() for name in RECEIVED)
        if changed and received(session, row.tenant_id, row.id):
            raise ConflictError(_HERE, code="received")


def _move(ctx: ListContext, project: Any, wanted: str | None) -> None:
    """The status moves by the project's own steps, with their checks and what
    they do. Back to planned or open there is no step, so it is left."""
    for code in _MOVES.get(wanted or "", ()):
        if project.status == wanted:
            return
        if code == "start" and project.status == "active":
            continue
        answer = carry_out(
            ctx,
            Project,
            code,
            project.id,
            key=Key("form", f"received:{ctx.key}:{code}"),
        )
        if answer.outcome not in (DONE, ALREADY_DONE):
            raise ActionRefused(_STATUS)


def _write(ctx: ListContext, offer: Any, project: Any) -> None:
    """What the other application says, onto the project here."""
    zone = company_zone(ctx.db, ctx.tenant_id)

    def at(day_: date | None) -> datetime | None:
        return datetime.combine(day_, time(12), zone) if day_ else None

    if offer.number and offer.number != project.code:
        if _used(ctx, offer.number):
            raise ActionRefused(_NUMBER)
    ctx.db.info[_TAKING] = True
    try:
        project.code = offer.number or project.code
        project.name = offer.name
        # a day the other application doesn't send stays as it is here
        project.starts_at = at(offer.starts_on) or project.starts_at
        project.due_at = at(offer.due_on) or project.due_at
        ctx.db.flush()  # a step reads the record again
        _move(ctx, project, offer.status)
        if offer.completed_on and project.status == "completed":
            project.completed_at = at(offer.completed_on)
        ctx.db.flush()
    finally:
        ctx.db.info.pop(_TAKING, None)


def _link(ctx: ListContext, offer: ProjectOffer, project: Any) -> None:
    if not _INTEGRATOR:
        raise ActionRefused(_NO_CONNECTION)
    if not _INTEGRATOR[0].link(
        ctx, offer.installation_id, str(project.id), offer.other_id
    ):
        raise ActionRefused(_TAKEN)
    offer.project_id = project.id
    offer.standing = OfferStanding.ACCEPTED


def _used(ctx: ListContext, number: str) -> bool:
    found = ctx.db.scalar(
        select(Project.id).where(
            Project.tenant_id == ctx.tenant_id, Project.code == number
        )
    )
    return found is not None


def take_new(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id, OfferStanding.WAITING)
    number = offer.number or f"EXT-{offer.id.hex[:8]}"
    if _used(ctx, number):
        raise ActionRefused(_NUMBER)
    made = make_project(ctx, uuid4(), {"code": number, "name": offer.name})
    project = _project(ctx, made)
    _write(ctx, offer, project)
    ctx.db.flush()
    _link(ctx, offer, project)


def take_known(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id, OfferStanding.WAITING)
    project = _project(ctx, UUID(str(values["known"])))
    _link(ctx, offer, project)
    # what the two say may differ: taking it is the next step
    offer.standing = OfferStanding.CHANGED


def changes(ctx: ListContext, record_id: str) -> list[tuple[LocalizedText, str]]:
    """What taking the change would write: here now, then what it says."""
    offer = ctx.db.get(ProjectOffer, UUID(record_id))
    if offer is None or offer.tenant_id != ctx.tenant_id or offer.project_id is None:
        return []
    project = _project(ctx, offer.project_id)
    zone = company_zone(ctx.db, ctx.tenant_id)

    def on(stamp: datetime | None) -> str:
        return stamp.astimezone(zone).date().isoformat() if stamp else "none"

    rows = (
        ("number", "Number", project.code, offer.number),
        ("name", "Name", project.name, offer.name),
        ("status", "Status", project.status, offer.status),
        ("starts", "Starts", on(project.starts_at), offer.starts_on),
        ("due", "Due", on(project.due_at), offer.due_on),
        ("completed", "Completed", on(project.completed_at), offer.completed_on),
    )
    return [
        (
            _words(f"change.{code}", label),
            f"{here} stays"
            if not there or str(there) == here
            else f"{here}, then {there}",
        )
        for code, label, here, there in rows
    ]


def take_change(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id, OfferStanding.CHANGED)
    _write(ctx, offer, _project(ctx, offer.project_id))
    offer.standing = OfferStanding.ACCEPTED


def undo(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """End a wrong match, with the reason; the offer waits again. A project made
    from it stays."""
    offer = _offer(ctx, record_id, OfferStanding.ACCEPTED, OfferStanding.CHANGED)
    reason = str(values.get("why") or "").strip()
    if not reason:
        raise ActionRefused(_REASON)
    if len(reason) > 240:
        raise ActionRefused(_LONG)
    if not _INTEGRATOR:
        raise ActionRefused(_NO_CONNECTION)
    refused = _INTEGRATOR[0].correct(
        ctx, offer.installation_id, str(offer.project_id), reason
    )
    if refused:
        raise ActionRefused(
            _NOT_UNDONE if refused == "not_permitted" else _NO_CONNECTION
        )
    offer.project_id = None
    offer.standing = OfferStanding.WAITING


def _is(*standings: OfferStanding) -> Any:
    def applies(record: Mapping[str, Any]) -> bool:
        held = record.get("standing")
        return str(getattr(held, "value", held)).lower() in {s.value for s in standings}

    return applies


ACTIONS: Final = (
    action(
        "take_new",
        _words("take_new", "Accept as new"),
        _RIGHT,
        take_new,
        confirm=_words("take_new_confirm", "Make a project from this?"),
        refusals=(_GONE, _NUMBER, _TAKEN, _NOT_YOURS, _STATUS),
        applies_to=_is(OfferStanding.WAITING),
    ),
    action(
        "take_known",
        _words("take_known", "It is this project"),
        _RIGHT,
        take_known,
        ask=(
            ActionField(
                "known",
                _words("known", "Project"),
                "record",
                record="project",
                required=True,
            ),
        ),
        refusals=(_GONE, _TAKEN, _NOT_YOURS),
        applies_to=_is(OfferStanding.WAITING),
    ),
    action(
        "take_change",
        _words("take_change", "Take the change"),
        _RIGHT,
        take_change,
        shows=changes,
        confirm=_words("take_change_confirm", "Write what it says onto the project?"),
        refusals=(_GONE, _NOT_YOURS, _NUMBER, _STATUS),
        applies_to=_is(OfferStanding.CHANGED),
    ),
    action(
        "undo",
        _words("undo", "Undo the match"),
        _RIGHT,
        undo,
        ask=(ActionField("why", _words("undo_reason", "Why"), "text", required=True),),
        refusals=(_GONE, _REASON, _LONG, _NOT_YOURS, _NOT_UNDONE, _NO_CONNECTION),
        applies_to=_is(OfferStanding.ACCEPTED, OfferStanding.CHANGED),
    ),
)

__all__ = [
    "ACTIONS",
    "KIND",
    "Integrator",
    "OfferStanding",
    "ProjectOffer",
    "install_integrator",
    "received",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ProjectOffer,
        "installation_id",
        reference(
            "Connection",
            why=(
                "The connection to the other application that offered it; no database "
                "key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
