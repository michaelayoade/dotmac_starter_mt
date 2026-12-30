"""Outages, what they touch and planned maintenance: declared beside the tables,
with the actions a person takes."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import ColumnType, Use, Viewer
from dotmac_kernel.display import company_zone, moment_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_assurance import commands, outages
from dotmac_network_assurance.contracts import (
    ImpactSeverity,
    IncidentState,
    MaintenanceState,
)
from dotmac_network_assurance.models import (
    Impact,
    Incident,
    MaintenanceWindow,
)

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_PICKED = _SHOWN | Use.FILTER


INCIDENT_READ = "network_assurance.incident.read"
INCIDENT_WRITE = "network_assurance.incident.change"
#: Only asks: a draft visit for one outage, which whoever plans visits plans.
ASK_VISIT = "network_assurance.incident.ask_visit"
#: The line an asked visit leaves in its outage's history.
VISIT_ASKED = "network_assurance.incident.visit_asked"
_NAMED = _SHOWN | Use.SEARCH

# The module keeps its own event table; no second history.
for _model in (Incident, Impact, MaintenanceWindow):
    audited(record=False)(_model)

existing(
    Incident,
    kind(
        "incident",
        "Outage record",
        read=INCIDENT_READ,
        change=INCIDENT_WRITE,
        ends=kept("The record of an outage, solved or not."),
        lifecycle=none("moved by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="summary",
        never_from_file=(
            "Customers are told when it is written: recorded as it happens, "
            "on its page."
        ),
    ),
    forms=True,
    code=text("Number", 80, uses=_NAMED),
    summary=text("What happened", 240, uses=_NAMED | Use.CREATE),
    severity=choice("How bad", ImpactSeverity, uses=_PICKED | Use.CREATE),
    state=choice("Status", IncidentState, uses=_PICKED),
    detected_at=moment("Since", uses=_PICKED | Use.SORT),
    resolved_at=moment("Solved", uses=_PICKED),
    confirmed_at=moment("Confirmed", uses=Use.PAGE),
    told_at=moment("Customers told", uses=Use.PAGE),
    customers_hit=whole("Customers hit", uses=_SHOWN),
    unknown_behind=text("Unknown behind", 400, uses=_SHOWN),
    planned=flag("Planned work", False, uses=_PICKED),
    cause=text("Cause", 200, uses=_PICKED),
)

existing(
    Impact,
    kind(
        "affected_item",
        "Affected item",
        read="network_assurance.affected_item.read",
        change="network_assurance.affected_item.change",
        ends=kept("What an outage hit; it stays with it."),
        lifecycle=none("recorded on its outage"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
    ),
    incident_id=link("incident", "Outage record", uses=_PICKED),
    subject_ref=text("Device, site or service", 200, uses=_NAMED),
    severity=choice("How bad", ImpactSeverity, uses=_PICKED),
    evaluated_at=moment("Added", uses=_SHOWN),
)

existing(
    MaintenanceWindow,
    kind(
        "maintenance_window",
        "Network maintenance",
        read="network_assurance.maintenance.read",
        change="network_assurance.maintenance.change",
        ends=kept("Planned work, done or cancelled."),
        lifecycle=none("planned and cancelled by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="summary",
        never_from_file=(
            "Customers are told when it is written: recorded as it happens, "
            "on its page."
        ),
    ),
    forms=True,
    code=text("Number", 80, uses=_NAMED),
    summary=text("Work", 240, uses=_NAMED | Use.CREATE),
    state=choice("Status", MaintenanceState, uses=_PICKED),
    starts_at=moment("Starts", uses=_PICKED | Use.SORT | Use.CREATE),
    ends_at=moment("Ends", uses=_SHOWN | Use.CREATE),
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_assurance.{code}", said)


_NOT_NOW = _word("refused.not_now", "That can't be done at this status.")
_AFFECTED = _word("ask.affected", "Device, site or service")


VISIT_STANDS = _word(
    "refused.visit_stands",
    "A visit for this outage is already asked for or planned.",
)
VISIT_OVER = _word(
    "refused.visit_over", "This outage is over: ask whoever plans visits."
)


def _do(command: Callable[[], object]) -> None:
    try:
        command()
    except ValueError:
        raise ActionRefused(_NOT_NOW) from None


_UNNAMED = _word(
    "refused.unnamed",
    "Say what happened in words customers read: no device reference.",
)
_BAD_TIME = _word(
    "refused.bad_time",
    "A time you give is in the past, after the start, and says why.",
)
_BEGAN = ActionField("began", _word("ask.began", "Began (if earlier)"), "datetime")
_WHY_TIME = ActionField(
    "why_time", _word("ask.why_time", "Why that time"), max_length=240
)
_WORDS = _word("ask.words", "What happened, as customers read it")


def shown(db: Any, tenant_id: UUID, refs: Sequence[str]) -> list[tuple[Any, str]]:
    """Before an outage is declared: how many are told, and what they read on
    their page. The message carries the words typed below."""
    count, said = outages.preview(db, tenant_id, refs)
    out = [
        (
            _word("shown.behind", "Customers behind this device"),
            "not known" if count is None else str(count),
        )
    ]
    if said:
        out.append((_word("shown.read", "They read on their page"), said))
    return out


def _confirm_shows(ctx: ListContext, record_id: UUID) -> list[tuple[Any, str]]:
    return shown(
        ctx.db,
        ctx.tenant_id,
        commands.named_refs(ctx.db, ctx.tenant_id, UUID(str(record_id))),
    )


def _moment(ctx: ListContext, value: object) -> datetime | None:
    """A typed moment, in the company's own time unless it says otherwise."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return moment_of(str(value), company_zone(ctx.db, ctx.tenant_id))


def _declare(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    named = [values.get("affected") or ""]
    named = outages.device_names(ctx.db, ctx.tenant_id, named)
    if outages.names_a_device(values["summary"], named):
        raise ActionRefused(_UNNAMED)
    try:
        return commands.declare(
            ctx.db,
            tenant_id=ctx.tenant_id,
            record_id=record_id,
            summary=values["summary"],
            severity=values["severity"],
            affected=values.get("affected") or "",
            actor_ref=ctx.actor_id,
            now=ctx.now,
            began=_moment(ctx, values.get("began")),
            why=str(values.get("why_time") or ""),
        )
    except commands.TimeRefused:
        raise ActionRefused(_BAD_TIME) from None


def _plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        return commands.plan_maintenance(
            ctx.db,
            tenant_id=ctx.tenant_id,
            record_id=record_id,
            summary=values["summary"],
            starts_at=values["starts_at"],
            ends_at=values["ends_at"],
            affected=values.get("affected") or "",
        )
    except commands.Unnamed:
        raise ActionRefused(_UNNAMED) from None


def _add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        commands.add_affected(
            ctx.db,
            tenant_id=ctx.tenant_id,
            incident_id=record_id,
            affected=values["affected"],
            now=ctx.now,
            summary=values.get("what") or "",
        )
    except commands.Unnamed:
        raise ActionRefused(_UNNAMED) from None
    except ValueError:
        raise ActionRefused(_NOT_NOW) from None


def _moving(to: IncidentState) -> Callable[..., None]:
    def move(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _do(
            lambda: commands.move(
                ctx.db,
                tenant_id=ctx.tenant_id,
                incident_id=record_id,
                to=to,
                actor_ref=ctx.actor_id,
            )
        )

    return move


_NOT_JOINED = _word(
    "refused.not_joined",
    "Pick another outage that is not solved; a declared one goes into a declared one.",
)


def _join(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        commands.join_into(
            ctx.db,
            tenant_id=ctx.tenant_id,
            incident_id=record_id,
            target_id=UUID(str(values["into"])),
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except ValueError:
        raise ActionRefused(_NOT_JOINED) from None


def _may_belong_to(
    db: Session, scope: Any, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """The other unsolved outages the known links join to each."""
    found: dict[UUID, str] = {}
    for row in db.scalars(
        select(Incident).where(
            Incident.tenant_id == scope.tenant_id,
            Incident.id.in_(list(ids)),
            Incident.resolved_at.is_(None),
        )
    ):
        codes = [o.code for o in outages.linked_outages(db, scope.tenant_id, row)]
        if codes:
            found[row.id] = ", ".join(codes)
    return found


def _confirm(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        commands.confirm(
            ctx.db,
            tenant_id=ctx.tenant_id,
            incident_id=record_id,
            summary=values.get("what") or "",
            actor_ref=ctx.actor_id,
        )
    except commands.Unnamed:
        raise ActionRefused(_UNNAMED) from None
    except ValueError:
        raise ActionRefused(_NOT_NOW) from None


def _solve(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        commands.solve(
            ctx.db,
            tenant_id=ctx.tenant_id,
            incident_id=record_id,
            what=values["what"],
            cause=str(values.get("caused_by") or ""),
            actor_ref=ctx.actor_id,
            now=ctx.now,
            ended=_moment(ctx, values.get("ended")),
            why=str(values.get("why_time") or ""),
        )
    except commands.TimeRefused:
        raise ActionRefused(_BAD_TIME) from None
    except ValueError:
        raise ActionRefused(_NOT_NOW) from None


def _followers() -> tuple[Any, ...]:
    try:
        return tuple(active_contributions(commands.FOLLOW_UP))
    except ContributionError:
        return ()


def _choices(ctx: ListContext) -> list[tuple[str, str]]:
    return [choice_ for entry in _followers() for choice_ in entry.target.choices(ctx)]


def _follow_up(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    incident = ctx.db.get(Incident, record_id)
    for entry in _followers():
        if values["what"] in dict(entry.target.choices(ctx)):
            entry.target.open(ctx, values["what"], record_id, incident.summary)
            return
    raise ActionRefused(_NOT_NOW)


#: The rights of the ticket side, without which its tickets are neither shown
#: nor linked.
_TICKETS_SEEN = "ticketing.read"
_TICKETS_WORKED = "ticketing.work"
#: The most tickets listed before the question.
_LISTED = 100
_NOT_OFFERED = _word(
    "refused.not_offered",
    "Give numbers from the list: open tickets of customers this outage hits.",
)


def _keeper() -> Any:
    """Who keeps the tickets of outages, or None."""
    return next(
        (one.target for one in _followers() if hasattr(one.target, "earlier")), None
    )


def _earlier_shows(
    ctx: ListContext, record_id: UUID
) -> list[tuple[LocalizedText, str]]:
    keeper = _keeper()
    if keeper is None or not ctx.can(_TICKETS_SEEN):
        return []
    found = keeper.earlier(ctx.db, ctx.tenant_id, UUID(str(record_id)))
    label = _word("shown.earlier", "Offered")
    out = [(label, f"{number}: {title}") for number, title in found[:_LISTED]]
    if len(found) > _LISTED:
        more = str(len(found) - _LISTED)
        out.append((_word("shown.more", "More, not listed"), more))
    if not found:
        nothing = "no open ticket of a customer named as hit"
        out.append((label, nothing))
    return out


def _link_earlier(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    keeper = _keeper()
    numbers = str(values["tickets"]).replace(",", " ").split()
    if (
        keeper is None
        or not (ctx.can(_TICKETS_SEEN) and ctx.can(_TICKETS_WORKED))
        or not keeper.link_earlier(ctx, record_id, numbers)
    ):
        raise ActionRefused(_NOT_OFFERED)


def _cancel(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: commands.cancel_maintenance(
            ctx.db, tenant_id=ctx.tenant_id, window_id=record_id
        )
    )


#: A Partner's target has ``right`` and ``count(db, tenant_id, incident_ids)``.
VISITS_THROUGH = "network_assurance.visits_through_tickets"


def _visits_through_tickets(
    db: Session, scope: Any, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, int]:
    """Said only to who may read visits; nothing where no one can count."""
    try:
        keepers: Any = active_contributions(VISITS_THROUGH)
    except ContributionError:
        return {}
    for one in keepers:
        if viewer.holds(one.target.right):
            return one.target.count(db, scope.tenant_id, ids)
    return {}


INCIDENT = resource(
    Incident,
    computed=(
        computed("may_belong_to", "May belong to", _may_belong_to),
        computed(
            "visits_through_tickets",
            "Visits made through its tickets",
            _visits_through_tickets,
            type=ColumnType.INTEGER,
        ),
    ),
    create=_declare,
    changes=False,
    # asked of the person by the other modules' givers and counts: not looked up
    # here, the answer is no for everybody
    asks_rights=rights_where_installed(
        ASK_VISIT,
        _TICKETS_SEEN,
        _TICKETS_WORKED,
        "ticketing.administer",
        "work_orders.visit.change",
        "work_orders.visit.read",
    ),
    ask=(
        ActionField("affected", _AFFECTED, max_length=200),
        _BEGAN,
        _WHY_TIME,
    ),
    refusals=(_UNNAMED, _BAD_TIME),
    actions=(
        record_kind.action(
            "add_affected",
            _word("action.add_affected", "Add affected"),
            INCIDENT_WRITE,
            _add,
            ask=(
                ActionField("affected", _AFFECTED, required=True, max_length=200),
                ActionField("what", _WORDS, max_length=240),
            ),
            refusals=(_NOT_NOW, _UNNAMED),
        ),
        record_kind.action(
            "confirm",
            _word("action.confirm", "Confirm the outage"),
            INCIDENT_WRITE,
            _confirm,
            ask=(ActionField("what", _WORDS, required=True, max_length=240),),
            shows=_confirm_shows,
            refusals=(_NOT_NOW, _UNNAMED),
            confirm=_word("confirm.confirm", "An outage? Its customers are told."),
        ),
        record_kind.action(
            "join",
            _word("action.join", "Join into another outage"),
            INCIDENT_WRITE,
            _join,
            ask=(
                ActionField(
                    "into",
                    _word("ask.into", "Outage"),
                    "record",
                    required=True,
                    record="incident",
                ),
            ),
            refusals=(_NOT_JOINED,),
            confirm=_word(
                "confirm.join",
                "One fault? This record ends and nothing is said to be solved.",
            ),
        ),
        record_kind.action(
            "investigate",
            _word("action.investigate", "Investigating"),
            INCIDENT_WRITE,
            _moving(IncidentState.INVESTIGATING),
            refusals=(_NOT_NOW,),
            confirm=_word("confirm.investigate", "Mark it as being looked into?"),
        ),
        record_kind.action(
            "monitor",
            _word("action.monitor", "Monitoring"),
            INCIDENT_WRITE,
            _moving(IncidentState.MONITORING),
            refusals=(_NOT_NOW,),
            confirm=_word("confirm.monitor", "Mark it as being watched?"),
        ),
        record_kind.action(
            "solve",
            _word("action.solve", "Solve"),
            INCIDENT_WRITE,
            _solve,
            ask=(
                ActionField(
                    "what",
                    _word("ask.what_was_done", "What was done"),
                    "textarea",
                    required=True,
                    max_length=2000,
                ),
                ActionField(
                    "caused_by",
                    _word("ask.cause", "What caused it"),
                    max_length=200,
                ),
                ActionField(
                    "ended",
                    _word("ask.ended", "Ended (if earlier)"),
                    "datetime",
                ),
                _WHY_TIME,
            ),
            refusals=(_NOT_NOW, _BAD_TIME),
            confirm=_word("confirm.solve", "Solved? Its customers are told."),
        ),
        record_kind.action(
            "link_earlier",
            _word("action.link_earlier", "Link earlier tickets"),
            INCIDENT_WRITE,
            _link_earlier,
            ask=(
                ActionField(
                    "tickets",
                    _word("ask.ticket_numbers", "Ticket numbers about this outage"),
                    "textarea",
                    required=True,
                    max_length=2000,
                ),
            ),
            shows=_earlier_shows,
            refusals=(_NOT_OFFERED,),
            when=lambda ctx: ctx.can(_TICKETS_WORKED) and _keeper() is not None,
            needs_module="ticketing",
        ),
        record_kind.action(
            "follow_up",
            _word("action.follow_up", "Make a ticket or visit"),
            INCIDENT_WRITE,
            _follow_up,
            ask=(
                ActionField(
                    "what",
                    _word("ask.follow_up", "What to make"),
                    "select",
                    required=True,
                    options=_choices,
                ),
            ),
            refusals=(_NOT_NOW, VISIT_STANDS, VISIT_OVER),
            when=lambda ctx: bool(_choices(ctx)),
        ),
    ),
)
AFFECTED = resource(Impact, changes=False)
MAINTENANCE = resource(
    MaintenanceWindow,
    create=_plan,
    changes=False,
    ask=(ActionField("affected", _AFFECTED, max_length=200),),
    refusals=(_UNNAMED,),
    actions=(
        record_kind.action(
            "cancel",
            _word("action.cancel", "Cancel"),
            "network_assurance.maintenance.change",
            _cancel,
            refusals=(_NOT_NOW,),
            confirm=_word("confirm.cancel", "Cancel this maintenance?"),
        ),
    ),
)
RESOURCES = (INCIDENT, AFFECTED, MAINTENANCE)

__all__ = [
    "ASK_VISIT",
    "INCIDENT_READ",
    "INCIDENT_WRITE",
    "RESOURCES",
    "VISIT_ASKED",
    "VISIT_OVER",
    "VISIT_STANDS",
]
