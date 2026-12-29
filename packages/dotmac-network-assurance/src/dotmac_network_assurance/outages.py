"""Who an outage hits, and telling them.

An impact names a device, a site or a service. Whose customers are behind it is
asked at the point ``network_assurance.who_is_hit``: whoever keeps services
answers and keeps its own record of it. Without anybody there, outages are
declared and solved as before and nobody is told."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    missing_parts,
)
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_assurance.contracts import (
    ClassifyImpact,
    ImpactSeverity,
    IncidentState,
    MaintenanceState,
    OpenIncident,
    ResolveIncident,
    UpdateIncident,
)
from dotmac_network_assurance.hit import (
    CUSTOMER,
    not_yet_told,
    note_heard,
    note_hit,
    note_told,
    told_of,
)
from dotmac_network_assurance.models import Impact, Incident, MaintenanceWindow
from dotmac_network_assurance.notices import tell
from dotmac_network_assurance.service import (
    classify_impact,
    note_declared,
    open_incident,
    resolve_incident,
    update_incident,
)
from dotmac_network_assurance.settings import DOMAIN, PROPOSAL_LAPSE_HOURS

#: Its entries' targets are a :class:`WhoIsHit`.
WHO_IS_HIT: Final = "network_assurance.who_is_hit"
#: Other modules' answer to "what is behind this?": each entry's target is
#: ``(db, tenant_id, ref) -> list[str]``, so that naming one box reaches what
#: hangs on it.
BEHIND: Final = "network_assurance.behind"
#: The known links, as far as they say. Each entry's target has
#: ``fed_only_by(db, tenant_id, ref) -> str``, the one thing that feeds it or ""
#: where that is not sure, and ``next_to(db, tenant_id, ref) -> list[str]``,
#: what it is linked to without saying which feeds which.
LINKS: Final = "network_assurance.links"
#: Why an outage was ended without a word to anybody: it went into another.
JOINED: Final = "joined"
#: On a customer hit who has heard of it through a linked outage.
TOLD_WITH: Final = "told_with"
#: How far up a chain of single feeds is followed.
_CHAIN: Final = 50
#: Serious alarms, offered as outages. Each entry's target has
#: ``standing(db, tenant_id, now) -> list[(alarm, affected, summary, severity)]``.
ALARMS: Final = "network_assurance.alarms"
_FROM_ALARM: Final = "alarm:"
#: What customers read where the outage's own words name a device.
UNNAMED_FAULT: Final = "A fault affects your service"
UNNAMED_SOLVED: Final = "The fault affecting your service is solved"
#: How long a solved outage is still asked about, for one solved elsewhere.
_RECENT: Final = timedelta(days=1)


class WhoIsHit(Protocol):
    def hit(
        self,
        db: Session,
        tenant_id: UUID,
        incident_id: UUID,
        refs: Sequence[str],
        *,
        summary: str,
        since: datetime,
    ) -> Sequence[UUID]:
        """Record what is behind these devices, sites and services; answer the
        customers newly hit. Asked again for the same outage, adds only."""
        ...

    def would_hit(
        self, db: Session, tenant_id: UUID, refs: Sequence[str]
    ) -> tuple[int, str]:
        """How many customers are behind these, and the words they would read;
        nothing is recorded."""
        ...

    def over(
        self, db: Session, tenant_id: UUID, incident_id: UUID, *, at: datetime
    ) -> Sequence[UUID]:
        """End the record; answer the customers whose part ended now."""
        ...

    def people(self, db: Session, tenant_id: UUID, customer_id: UUID) -> Sequence[UUID]:
        """The parties to tell for that customer."""
        ...


def _over(db: Session, tenant_id: UUID, incident_id: UUID) -> None:
    """Whoever made something from this outage hears that it is over (said again
    by a later run; what is told is told once)."""
    try:
        entries = active_contributions("network_assurance.follow_up")
    except ContributionError:
        return
    for entry in entries:
        over = getattr(entry.target, "over", None)  # type: ignore[attr-defined]
        if over is not None:
            over(db, tenant_id, incident_id)


def _partners() -> tuple[WhoIsHit, ...]:
    try:
        return tuple(
            entry.target  # type: ignore[attr-defined]
            for entry in active_contributions(WHO_IS_HIT)
        )
    except ContributionError:
        return ()


def _with_what_is_behind(
    db: Session, tenant_id: UUID, refs: Sequence[str]
) -> list[str]:
    try:
        entries = active_contributions(BEHIND)
    except ContributionError:
        return list(refs)
    # what is behind a thing may have things behind it: each is asked once
    found = dict.fromkeys(refs)
    asked = list(found)
    while asked:
        ref = asked.pop(0)
        for entry in entries:
            for behind in entry.target(db, tenant_id, ref):  # type: ignore[attr-defined]
                if behind not in found:
                    found[behind] = None
                    asked.append(behind)
    return list(found)


def _link_partners(name: str) -> list[Any]:
    try:
        entries = active_contributions(LINKS)
    except ContributionError:
        return []
    found = (getattr(entry.target, name, None) for entry in entries)  # type: ignore[attr-defined]
    return [one for one in found if one is not None]


def sure_behind(db: Session, tenant_id: UUID, ref: str, upper: str) -> bool:
    """Every known way to ``ref`` runs through ``upper``: one directed feed at
    each step up. Where nobody says so, it is not sure."""
    feeders = _link_partners("fed_only_by")
    seen = {ref}
    at = ref
    for _ in range(_CHAIN):
        up = {said for ask in feeders if (said := ask(db, tenant_id, at))}
        if len(up) != 1:
            return False
        at = up.pop()
        if at == upper:
            return True
        if at in seen:
            return False
        seen.add(at)
    return False


def _linked(
    db: Session, tenant_id: UUID, one: Sequence[str], two: Sequence[str]
) -> bool:
    """The known links join them: either is behind the other, or next to it."""
    for near, far in ((one, two), (two, one)):
        reach = set(_with_what_is_behind(db, tenant_id, list(near)))
        for ask in _link_partners("next_to"):
            for ref in near:
                reach.update(ask(db, tenant_id, ref))
        if reach & set(far):
            return True
    return False


def _refs(db: Session, tenant_id: UUID, incident_id: UUID) -> list[str]:
    """The devices, sites and services an outage names."""
    return list(
        db.scalars(
            select(Impact.subject_ref).where(
                Impact.tenant_id == tenant_id,
                Impact.incident_id == incident_id,
                Impact.subject_kind != CUSTOMER,
            )
        )
    )


def linked_outages(db: Session, tenant_id: UUID, incident: Incident) -> list[Incident]:
    """Other unsolved outages the known links join to this one."""
    mine = _refs(db, tenant_id, incident.id)
    if not mine:
        return []
    return [
        other
        for other in db.scalars(
            select(Incident)
            .where(
                Incident.tenant_id == tenant_id,
                Incident.resolved_at.is_(None),
                Incident.id != incident.id,
            )
            .order_by(Incident.detected_at, Incident.id)
        )
        if _linked(db, tenant_id, mine, _refs(db, tenant_id, other.id))
    ]


def _heard_with(db: Session, tenant_id: UUID, incident: Incident) -> dict[UUID, str]:
    """Customers already told of a linked outage still standing, and its number:
    one fault seen twice is told once."""
    heard: dict[UUID, str] = {}
    for other in linked_outages(db, tenant_id, incident):
        if other.state == IncidentState.PROPOSED:
            continue
        for customer_id in told_of(db, tenant_id, other.id):
            heard.setdefault(customer_id, other.code)
    return heard


def _heard_later(db: Session, tenant_id: UUID, incident: Incident) -> set[UUID]:
    """Customers a linked outage still hits, or hit longer: they hear that it is
    over when that one ends, not before."""
    mine = _refs(db, tenant_id, incident.id)
    ended = incident.resolved_at
    later: set[UUID] = set()
    for other in db.scalars(
        select(Incident).where(
            Incident.tenant_id == tenant_id,
            Incident.id != incident.id,
            Incident.state != IncidentState.PROPOSED,
            Incident.resolved_at.is_(None) | (Incident.resolved_at > ended),
        )
    ):
        if other.resolution_code == JOINED:
            continue
        theirs = _refs(db, tenant_id, other.id)
        if mine and theirs and _linked(db, tenant_id, mine, theirs):
            # and whom it hits: they were not told again, and are still down
            later |= told_of(db, tenant_id, other.id) | {
                UUID(ref)
                for ref in db.scalars(
                    select(Impact.subject_ref).where(
                        Impact.tenant_id == tenant_id,
                        Impact.incident_id == other.id,
                        Impact.subject_kind == CUSTOMER,
                    )
                )
            }
    return later


def name_hit(db: Session, *, tenant_id: UUID, incident: Incident) -> int:
    """Ask who is hit, or end it when the outage is over, and tell them."""
    if incident.state == IncidentState.PROPOSED:
        return 0  # nobody hears of it before a person confirms it
    hit = 0
    solved = incident.resolved_at is not None
    joined = incident.resolution_code == JOINED
    refs: list[str] = []
    if not solved:
        refs = list(
            db.scalars(
                select(Impact.subject_ref).where(
                    Impact.tenant_id == tenant_id,
                    Impact.incident_id == incident.id,
                    Impact.subject_kind != CUSTOMER,
                )
            )
        )
    named = list(refs)
    refs = _with_what_is_behind(db, incident.tenant_id, refs)
    partners = _partners()
    told = 0
    # asked again at each sending: a device may have been named or added since
    unfit = names_a_device(incident.summary, device_names(db, tenant_id, refs))
    if not solved and incident.customers_hit is None:
        incident.planned = _in_planned_work(db, tenant_id, incident, refs)
    for partner in partners:
        if solved:
            customers = partner.over(
                db, tenant_id, incident.id, at=incident.resolved_at
            )
        else:
            customers = partner.hit(
                db,
                tenant_id,
                incident.id,
                refs,
                summary=UNNAMED_FAULT if unfit else incident.summary,
                since=incident.detected_at,
            )
        hit += len(customers)
        if joined:
            continue  # it went into another: nothing is said of this one
        now = datetime.now(UTC)
        if unfit and not solved:
            note_hit(db, tenant_id, incident, customers, now)
            waiting = not_yet_told(db, tenant_id, incident)
            why = dict.fromkeys(waiting, "words name a device")
            note_told(db, tenant_id, incident, waiting, [], now, why)
            continue
        if solved:
            held_back = _heard_later(db, tenant_id, incident)
            told += len(
                tell(
                    db,
                    tenant_id=tenant_id,
                    incident=incident,
                    customer_ids=[c for c in customers if c not in held_back],
                    people=partner.people,
                    solved=True,
                    # who heard of it always hears that it is over
                    words=UNNAMED_SOLVED if unfit else "",
                )
            )
            continue
        note_hit(db, tenant_id, incident, customers, now)
        # everybody hit and not yet told, not only those found this time
        waiting = not_yet_told(db, tenant_id, incident)
        heard = _heard_with(db, tenant_id, incident) if waiting else {}
        for customer_id in [c for c in waiting if c in heard]:
            note_heard(
                db,
                tenant_id,
                incident,
                customer_id,
                f"{TOLD_WITH} {heard[customer_id]}",
            )
        waiting = [c for c in waiting if c not in heard]
        why: dict[UUID, str] = {}
        reached = tell(
            db,
            tenant_id=tenant_id,
            incident=incident,
            customer_ids=waiting,
            people=partner.people,
            solved=False,
            why=why,
        )
        note_told(db, tenant_id, incident, waiting, reached, now, why)
        told += len(reached)
    if not solved and incident.customers_hit is None:
        # nothing found is not nobody: the count stays empty and says why
        if hit:
            incident.customers_hit = hit
        incident.unknown_behind = None if hit else ", ".join(named)[:400] or None
    if solved and not joined:
        _over(db, tenant_id, incident.id)
    if told and incident.told_at is None:
        incident.told_at = datetime.now(UTC)
    return hit


def _in_planned_work(
    db: Session, tenant_id: UUID, incident: Incident, refs: Sequence[str]
) -> bool:
    """Planned work on any of what it touches covered the moment it was seen."""
    for window in db.scalars(
        select(MaintenanceWindow).where(
            MaintenanceWindow.tenant_id == tenant_id,
            MaintenanceWindow.state != MaintenanceState.CANCELLED,
            MaintenanceWindow.starts_at <= incident.detected_at,
            MaintenanceWindow.ends_at >= incident.detected_at,
        )
    ):
        if set(window.scope_refs) & set(refs):
            return True
    return False


def _record(
    db: Session,
    tenant_id: UUID,
    ref: str,
    said: tuple[str, str, str],
    now: datetime,
    *,
    state: IncidentState = IncidentState.PROPOSED,
) -> Incident:
    affected, summary, severity = said
    try:
        how_bad = ImpactSeverity(severity.lower())
    except ValueError:
        how_bad = ImpactSeverity.MAJOR
    made = open_incident(
        db,
        tenant_id=tenant_id,
        command=OpenIncident(
            code=f"INC-{uuid4().hex[:10].upper()}",
            summary=summary[:240],
            severity=how_bad,
            detected_at=now,
            detection_ref=ref,
            source_observation_refs=(ref,),
            state=state,
        ),
    )
    classify_impact(
        db,
        tenant_id=tenant_id,
        command=ClassifyImpact(
            incident_id=made.id,
            subject_ref=affected,
            subject_kind="alarm",
            severity=how_bad,
            topology_path_ref=None,
            reason_code="alarm",
            evaluated_at=now,
        ),
    )
    return db.get(Incident, made.id)


#: Partners answer ``(db, tenant_id, refs) -> [str]``: what those devices and
#: all others of the organisation are called.
NAMES_OF: Final = "network_assurance.names_of"
_ADDRESS: Final = re.compile(
    # a full stop or bracket behind an address doesn't hide it
    r"(?<!\d)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)"
    r"|(?:[0-9a-f]{1,4}:){2,}[0-9a-f:]*"
    r"|(?<![\w:])(?:[0-9a-f]{1,4})?::[0-9a-f]{1,4}(?![\w])"
    r"|(?<![\w:])[0-9a-f]{1,4}::(?![\w])"
    r"|(?<![\w-])(?:[0-9a-f]{2}-){5}[0-9a-f]{2}(?![\w-])",
    re.IGNORECASE,
)


def device_names(db: Session, tenant_id: UUID, refs: Sequence[str]) -> list[str]:
    """The references and every name the records give those devices."""
    found = [ref for ref in refs if ref]
    try:
        entries = active_contributions(NAMES_OF)
    except ContributionError:
        return found
    for entry in entries:
        found += entry.target(db, tenant_id, refs)  # type: ignore[attr-defined]
    return found


def names_a_device(words: str, names: Sequence[str]) -> bool:
    """Words a customer reads never hold a device's reference, name or code, nor
    any network address."""
    said = words.casefold()
    return bool(_ADDRESS.search(said)) or any(
        re.search(rf"(?<!\w){re.escape(name.strip().casefold())}(?!\w)", said)
        for name in names
        if name and name.strip()
    )


def covering(db: Session, tenant_id: UUID, device_ref: str) -> Incident | None:
    """The declared outage not yet solved that this device is named by or
    behind. A proposal nobody confirmed covers nothing."""
    for incident in db.scalars(
        select(Incident)
        .where(
            Incident.tenant_id == tenant_id,
            Incident.resolved_at.is_(None),
            Incident.state != IncidentState.PROPOSED,
        )
        .order_by(Incident.detected_at, Incident.id)
    ):
        named = db.scalars(
            select(Impact.subject_ref).where(
                Impact.tenant_id == tenant_id,
                Impact.incident_id == incident.id,
                Impact.subject_kind != CUSTOMER,
            )
        )
        if device_ref in _with_what_is_behind(db, tenant_id, list(named)):
            return incident
    return None


def preview(
    db: Session, tenant_id: UUID, device_refs: Sequence[str]
) -> tuple[int | None, str]:
    """How many customers are behind these devices, each counted once, and what
    they read; ``None``: nobody can say."""
    refs = _with_what_is_behind(db, tenant_id, list(device_refs))
    found = [partner.would_hit(db, tenant_id, refs) for partner in _partners()]
    if not found:
        return None, ""
    return sum(count for count, _ in found), found[0][1]


def declare_from_alarm(
    db: Session,
    *,
    tenant_id: UUID,
    alert_id: UUID,
    device_ref: str,
    severity: str,
    summary: str,
    actor_ref: str,
    since: datetime,
    now: datetime,
) -> Incident | None:
    """The outage of this alarm, declared: the proposal made from it confirmed,
    or a new one. ``None``: a declared outage already covers the device.
    ``summary`` is what customers read."""
    ref = f"{_FROM_ALARM}{alert_id}"
    incident = db.scalar(
        select(Incident)
        .where(
            Incident.tenant_id == tenant_id,
            Incident.detection_ref == ref,
            Incident.resolved_at.is_(None),
        )
        .with_for_update()
    )
    if incident is None:  # an alarm that joined another's outage
        incident = next(
            (
                row
                for row in db.scalars(
                    select(Incident)
                    .where(
                        Incident.tenant_id == tenant_id,
                        Incident.resolved_at.is_(None),
                        Incident.detection_ref.startswith(_FROM_ALARM),
                    )
                    .with_for_update()
                )
                if ref in row.source_observation_refs
            ),
            None,
        )
    if incident is not None:
        if incident.state != IncidentState.PROPOSED:
            return None
        incident.summary = summary
        update_incident(
            db,
            tenant_id=tenant_id,
            command=UpdateIncident(
                incident_id=incident.id,
                expected=IncidentState.PROPOSED,
                requested=IncidentState.OPEN,
                evidence_ref=actor_ref,
            ),
        )
    else:
        if covering(db, tenant_id, device_ref) is not None:
            return None
        incident = _record(
            db,
            tenant_id,
            ref,
            (device_ref, summary, severity),
            since,
            state=IncidentState.OPEN,
        )
        note_declared(db, incident, actor_ref, now)
    name_hit(db, tenant_id=tenant_id, incident=incident)
    return incident


def propose(db: Session, *, tenant_id: UUID, now: datetime) -> int:
    """One proposed outage for each serious alarm; a proposal whose alarm is
    over is dropped. Nothing is told. With whoever raises alarms switched off,
    none is known to be over: proposals stay until they lapse."""
    try:
        sources = [entry.target for entry in active_contributions(ALARMS)]
    except ContributionError:
        return 0
    standing = {
        f"{_FROM_ALARM}{alarm}": (affected, summary, severity)
        for source in sources
        for alarm, affected, summary, severity in source.standing(  # type: ignore[attr-defined]
            db, tenant_id, now
        )
    }
    mine = db.scalars(
        select(Incident).where(
            Incident.tenant_id == tenant_id,
            Incident.detection_ref.startswith(_FROM_ALARM),
        )
    ).all()
    unseen = bool(missing_parts(ALARMS))
    hours = int(
        resolve_value(db, DOMAIN, PROPOSAL_LAPSE_HOURS.key, tenant_id=tenant_id)
        or PROPOSAL_LAPSE_HOURS.default
    )
    for incident in mine:
        if incident.state != IncidentState.PROPOSED:
            continue
        seen = incident.detected_at
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        lapsed = now - seen > timedelta(hours=hours)
        over = not unseen and not set(_alarm_refs(incident)) & set(standing)
        if over or lapsed:
            resolve_incident(
                db,
                tenant_id=tenant_id,
                command=ResolveIncident(
                    incident_id=incident.id,
                    expected=IncidentState.PROPOSED,
                    resolution_code="lapsed" if lapsed else "alarm_over",
                    resolution_summary="Nobody confirmed it in time"
                    if lapsed
                    else "The alarm ended before anybody confirmed it",
                    resolved_at=now,
                    evidence_ref=incident.detection_ref,
                ),
            )
    known = {ref for incident in mine for ref in _alarm_refs(incident)}
    # one proposal a device; only a declared outage hides what is behind it
    open_on = set(
        db.scalars(
            select(Impact.subject_ref)
            .join(Incident, Incident.id == Impact.incident_id)
            .where(Impact.tenant_id == tenant_id, Incident.resolved_at.is_(None))
        )
    )
    made = 0
    for ref, (affected, summary, severity) in standing.items():
        if (
            ref in known
            or affected in open_on
            or covering(db, tenant_id, affected) is not None
        ):
            continue
        if _joins_a_proposal(db, tenant_id, ref, affected, severity, now):
            open_on.add(affected)
            continue
        _record(db, tenant_id, ref, (affected, summary, severity), now)
        open_on.add(affected)
        made += 1
    return made


def _alarm_refs(incident: Incident) -> list[str]:
    """The alarms an outage was made from."""
    return list(
        dict.fromkeys([incident.detection_ref, *incident.source_observation_refs])
    )


def _joins_a_proposal(
    db: Session,
    tenant_id: UUID,
    ref: str,
    affected: str,
    severity: str,
    now: datetime,
) -> bool:
    """One outage for a fault and what is surely behind it, while nobody has
    confirmed it yet. Unsure, it stays a proposal of its own."""
    for incident in db.scalars(
        select(Incident)
        .where(
            Incident.tenant_id == tenant_id,
            Incident.resolved_at.is_(None),
            Incident.state == IncidentState.PROPOSED,
            Incident.detection_ref.startswith(_FROM_ALARM),
        )
        .order_by(Incident.detected_at, Incident.id)
    ):
        named = _refs(db, tenant_id, incident.id)
        if not named:
            continue
        below = any(sure_behind(db, tenant_id, affected, one) for one in named)
        above = all(sure_behind(db, tenant_id, one, affected) for one in named)
        if not (below or above):
            continue
        try:
            how_bad = ImpactSeverity(severity.lower())
        except ValueError:
            how_bad = ImpactSeverity.MAJOR
        classify_impact(
            db,
            tenant_id=tenant_id,
            command=ClassifyImpact(
                incident_id=incident.id,
                subject_ref=affected,
                subject_kind="alarm",
                severity=how_bad,
                topology_path_ref=None,
                reason_code="alarm_joined",
                evaluated_at=now,
            ),
        )
        incident.source_observation_refs = [*_alarm_refs(incident), ref]
        db.flush()
        return True
    return False


def name_who_is_hit(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    told = 0
    with sessions.transaction() as db:
        propose(db, tenant_id=tenant_id, now=datetime.now(UTC))
        since = datetime.now(UTC) - _RECENT
        for incident in db.scalars(
            select(Incident).where(
                Incident.tenant_id == tenant_id,
                Incident.resolved_at.is_(None) | (Incident.resolved_at > since),
            )
        ).all():
            told += name_hit(db, tenant_id=tenant_id, incident=incident)
    return JobOutcome(
        detail=None if _partners() else "no_records",
        counters={"hit": told},
    )


__all__ = [
    "LINKS",
    "linked_outages",
    "sure_behind",
    "WHO_IS_HIT",
    "WhoIsHit",
    "NAMES_OF",
    "covering",
    "device_names",
    "declare_from_alarm",
    "name_hit",
    "name_who_is_hit",
    "names_a_device",
    "preview",
]
