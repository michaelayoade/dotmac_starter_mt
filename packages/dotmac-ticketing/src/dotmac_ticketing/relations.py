"""Related, duplicate and merged tickets.

``relate`` and ``unrelate`` link two tickets as related or duplicate (a pair is
stored once and found from either side); ``merge`` folds one ticket into
another. Every function runs in the CALLER's save (flush only, never commit or
open a savepoint). Every removal leaves a line in the ticket's history, and a
change that changes nothing writes nothing.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, service
from dotmac_ticketing.contracts import (
    MERGED_INTO,
    NO_GUARD,
    Holds,
    MergeRefused,
    MergeResult,
    MoveRefused,
    MoveRequest,
    StaleTicketVersion,
    TicketActor,
)
from dotmac_ticketing.conversation import COMMENT_KIND, MERGE_NOTE
from dotmac_ticketing.lifecycle import Status, TransitionError, check_transition
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketLinkRow,
    TicketMention,
    TicketPerson,
    TicketRelation,
)
from dotmac_ticketing.ports import TICKET_KIND, TicketingPorts, ticketing_ports
from dotmac_ticketing.reasons import resolve_reason

#: The kinds ``relate`` takes. ``merged_into`` is written only by ``merge``.
RELATION_KINDS: Final = ("related", "duplicate")

_MAX_REASON = 500


def _kind(kind: str) -> str:
    if kind not in RELATION_KINDS:
        raise BadRequestError(
            f"relation kind must be one of {', '.join(RELATION_KINDS)}"
        )
    return kind


def _reason(reason: str | None) -> str | None:
    text = (reason or "").strip() or None
    if text is not None and len(text) > _MAX_REASON:
        raise BadRequestError(f"reason must be at most {_MAX_REASON} characters")
    return text


def _pair(scope: TenantScope, a: UUID, b: UUID, kind: str):  # type: ignore[no-untyped-def]
    return and_(
        TicketRelation.tenant_id == scope.tenant_id,
        TicketRelation.kind == kind,
        or_(
            and_(TicketRelation.ticket_id == a, TicketRelation.other_id == b),
            and_(TicketRelation.ticket_id == b, TicketRelation.other_id == a),
        ),
    )


def _lock_pair(db: Session, scope: TenantScope, a: UUID, b: UUID) -> None:
    """Lock both tickets in id order, so two commands on the same pair (from
    either side) take turns instead of each seeing the pair as absent."""
    db.flush()
    db.scalars(
        select(TenantTicket.id)
        .where(TenantTicket.tenant_id == scope.tenant_id, TenantTicket.id.in_([a, b]))
        .order_by(TenantTicket.id)
        .with_for_update()
    ).all()


def _same_requester(a: TenantTicket, b: TenantTicket) -> bool:
    """Ids decide when both tickets have one; the e-mail only otherwise."""
    if a.requested_by_id is not None and b.requested_by_id is not None:
        return a.requested_by_id == b.requested_by_id
    mail = lambda t: (t.requester_email or "").strip().casefold()  # noqa: E731
    if not mail(a) and not mail(b):
        # Two empty addresses say nothing: the same only when neither has an id.
        return a.requested_by_id is None and b.requested_by_id is None
    return mail(a) == mail(b)


def same_requester(
    db: Session, *, scope: TenantScope, ticket_id: UUID, other_id: UUID
) -> bool:
    """Whether two tickets have the same requester: by id when both have one,
    by e-mail otherwise (two empty addresses count only when neither has an id).
    This is the question a merge asks before it shows one customer's words to
    another. It checks no rights; the application decides who may ask."""
    a = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    b = service.get_ticket(db, scope=scope, ticket_id=other_id)
    assert a is not None and b is not None
    return _same_requester(a, b)


def relate(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    other_id: UUID,
    kind: str,
    reason: str | None,
    ports: TicketingPorts | None = None,
) -> None:
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    kind = _kind(kind)
    if ticket_id == other_id:
        raise BadRequestError("a ticket cannot be related to itself")
    note = _reason(reason)
    _lock_pair(db, scope, ticket_id, other_id)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    other = service.get_ticket(db, scope=scope, ticket_id=other_id)
    if other is None:
        raise NotFoundError("the other ticket was not found")
    if db.scalar(
        select(TicketRelation.id).where(_pair(scope, ticket_id, other_id, kind))
    ):
        return  # already related: nothing changes
    at = actions._now()
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="relations",
        lines=[("relation", None, f"{kind}:{other_id}")],
        at=at,
        reason=note,
    )
    db.add(
        TicketRelation(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            ticket_id=ticket_id,
            other_id=other_id,
            kind=kind,
            reason=note,
            actor_kind=actor.kind,
            actor_id=actor.party_id,
            at=at,
        )
    )
    db.flush()


def unrelate(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    other_id: UUID,
    kind: str,
    reason: str | None,
    ports: TicketingPorts | None = None,
) -> None:
    """Remove a relation. The removal always leaves a line in the history of the
    ticket (what was removed and why), so the table never loses a fact silently."""
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    kind = _kind(kind)  # a merge is undone by no command
    note = _reason(reason)
    _lock_pair(db, scope, ticket_id, other_id)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    if not db.scalar(
        select(TicketRelation.id).where(_pair(scope, ticket_id, other_id, kind))
    ):
        return  # not related: nothing changes
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="relations",
        lines=[("relation", f"{kind}:{other_id}", None)],
        at=actions._now(),
        reason=note,
    )
    db.execute(delete(TicketRelation).where(_pair(scope, ticket_id, other_id, kind)))
    db.flush()


def related_to(
    db: Session, *, scope: TenantScope, ticket_id: UUID
) -> tuple[tuple[str, UUID], ...]:
    """(kind, other ticket id) for every relation of the ticket, either side."""
    rows = db.execute(
        select(TicketRelation.kind, TicketRelation.ticket_id, TicketRelation.other_id)
        .where(
            TicketRelation.tenant_id == scope.tenant_id,
            or_(
                TicketRelation.ticket_id == ticket_id,
                TicketRelation.other_id == ticket_id,
            ),
        )
        .order_by(TicketRelation.at, TicketRelation.id)
    ).all()
    return tuple(
        (kind, other if first == ticket_id else first) for kind, first, other in rows
    )


def merge(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    into_id: UUID,
    into_version: int,
    reason: str | None,
    ports: TicketingPorts | None = None,
    accept_different_requesters: bool = False,
) -> MergeResult:
    """Fold ``ticket_id`` into ``into_id``: locks both tickets in id order, moves
    comments, mentions, files, people and links (keeping one of each), marks the
    source merged, relates it to the target, and writes one system comment on
    each. Of two merges at once one wins; the other finds the versions moved."""
    actions._may(actor, holds, actions.ADMINISTER)
    ports = ports or ticketing_ports()
    if ticket_id == into_id:
        raise BadRequestError("a ticket cannot be merged into itself")
    note = _reason(reason)
    # Lock both rows in id order, so two merges cannot wait on each other.
    db.flush()
    locked = db.scalars(
        select(TenantTicket)
        .where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.id.in_([ticket_id, into_id]),
        )
        .order_by(TenantTicket.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if len(locked) != 2:
        raise NotFoundError("a ticket to merge was not found")
    source = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    target = service.get_ticket(db, scope=scope, ticket_id=into_id)
    assert target is not None
    if target.status in (Status.MERGED.value, Status.CANCELLED.value):
        raise BadRequestError(
            f"a ticket cannot be merged into a {target.status} ticket"
        )
    if source.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {source.version}, not {expected_version}"
        )
    if target.version != into_version:
        raise StaleTicketVersion(
            f"ticket is at version {target.version}, not {into_version}"
        )
    different = not _same_requester(source, target)
    if different and not accept_different_requesters:
        raise BadRequestError(
            "these tickets have different requesters: merging would show one "
            "customer's words to the other; accept it explicitly to merge"
        )
    # May the source become merged at all? Asked before anything moves.
    try:
        check_transition(Status(source.status), Status.MERGED)
    except TransitionError as exc:
        raise MergeRefused(
            "This ticket can't be merged: reopen it first.", refusal="closed"
        ) from exc
    resolve_reason(db, scope, None, Status.MERGED)
    if ports.guard is not NO_GUARD:
        verdict = ports.guard.may_move(  # type: ignore[union-attr]
            db,
            scope,
            MoveRequest(
                ticket_id=ticket_id,
                current=Status(source.status),
                target=Status.MERGED,
                reason=None,
                actor=actor,
            ),
        )
        if not verdict.allowed:
            raise MoveRefused(verdict.reason or "this move is not allowed now")
    at = actions._now()
    tenant = scope.tenant_id
    source_before = actions._snapshot(source)
    source_number, target_number = source.number, target.number
    old_source_status, old_source_version = source.status, source.version

    # What moves. Counted so the result and the history say how much.
    comment_ids = list(
        db.scalars(
            select(TenantTicketComment.id).where(
                TenantTicketComment.tenant_id == tenant,
                TenantTicketComment.ticket_id == ticket_id,
            )
        ).all()
    )
    if comment_ids:
        db.execute(
            update(TenantTicketComment)
            .where(
                TenantTicketComment.tenant_id == tenant,
                TenantTicketComment.id.in_(comment_ids),
            )
            .values(
                ticket_id=into_id,
                **({"is_internal": True} if different else {}),
            )
            .execution_options(synchronize_session=False)
        )
    mentions = db.execute(
        update(TicketMention)
        .where(TicketMention.tenant_id == tenant, TicketMention.ticket_id == ticket_id)
        .values(ticket_id=into_id)
        .execution_options(synchronize_session=False)
    ).rowcount
    people_moved = 0
    target_rows = {
        (r.person_id, r.role): r
        for r in db.scalars(
            select(TicketPerson).where(
                TicketPerson.tenant_id == tenant,
                TicketPerson.ticket_id == into_id,
                TicketPerson.left_at.is_(None),
            )
        ).all()
    }
    for row in db.scalars(
        select(TicketPerson).where(
            TicketPerson.tenant_id == tenant, TicketPerson.ticket_id == ticket_id
        )
    ).all():
        if row.left_at is None:
            held = target_rows.get((row.person_id, row.role))
            if held is not None:
                if held.source == "rule" and row.source != "rule":
                    held.source = row.source  # a person wins over a rule
                row.left_at = at  # the target has this one already: keep one
                continue
            target_rows[(row.person_id, row.role)] = row
            people_moved += 1
        row.ticket_id = into_id
    links_moved = 0
    target_links = {
        (r.kind, r.ref_id, r.ref_text)
        for r in db.scalars(
            select(TicketLinkRow).where(
                TicketLinkRow.tenant_id == tenant, TicketLinkRow.ticket_id == into_id
            )
        ).all()
    }
    for link in db.scalars(
        select(TicketLinkRow).where(
            TicketLinkRow.tenant_id == tenant, TicketLinkRow.ticket_id == ticket_id
        )
    ).all():
        key = (link.kind, link.ref_id, link.ref_text)
        if key in target_links:
            db.delete(link)
            continue
        target_links.add(key)
        link.ticket_id = into_id
        links_moved += 1
    db.flush()
    # Files must never become more visible. The ticket's own files follow the
    # target's description rule, so when the source's description is hidden, or
    # the requesters differ, they are re-homed on the internal "was merged into
    # this ticket" comment below, where the core's comment rule hides them
    # whatever the application stores.
    rehome = source.description_internal or different
    own_files: tuple = ()
    if ports.files is not None:
        if rehome:
            own_files = tuple(
                ports.files.list(db, scope, TICKET_KIND, [ticket_id]).get(ticket_id, ())
            )
        ports.files.move(db, scope, ticket_id, into_id)
    target_note_id = uuid4()
    moved = (
        ("comments", len(comment_ids)),
        ("mentions", int(mentions or 0)),
        ("people", people_moved),
        ("links", links_moved),
    )

    # The source becomes merged; the relation says where it went.
    db.add(
        TicketRelation(
            id=uuid4(),
            tenant_id=tenant,
            ticket_id=ticket_id,
            other_id=into_id,
            kind=MERGED_INTO,
            reason=note,
            actor_kind=actor.kind,
            actor_id=actor.party_id,
            at=at,
        )
    )
    db.flush()
    source = service._transition_ticket(
        db,
        scope=scope,
        actor=actor,
        ticket_id=ticket_id,
        expected_version=expected_version,
        target=Status.MERGED,
        at=at,
        allow_merged=True,
        extra_lines=[("merged_into", None, str(into_id))],
    )
    notes = [
        (ticket_id, f"Merged into {target_number}.", True),
        (into_id, f"{source_number} was merged into this ticket.", True),
    ]
    if different:
        # The first customer is told, without a word about the other ticket.
        notes.append((ticket_id, "This ticket was merged into another ticket.", False))
    for who, text_, internal in notes:
        db.add(
            TenantTicketComment(
                id=target_note_id if who == into_id and internal else uuid4(),
                tenant_id=tenant,
                ticket_id=who,
                body=text_
                + (f" {note}" if note and who == ticket_id and internal else ""),
                is_internal=internal,
                author_id=None,
                author_kind="system",
                author_email=None,
                author_code=MERGE_NOTE,
                created_at=at,
            )
        )
    db.flush()
    if own_files and ports.files is not None:
        ports.files.attach(
            db,
            scope,
            COMMENT_KIND,
            target_note_id,
            own_files,
            "internal",
            actor,
            into_id,
        )
    actions._after_move(
        ports,
        db,
        scope,
        actor,
        source,
        source_before,
        old_source_status,
        old_source_version,
        at,
        command="merge",
        merged_into=into_id,
    )
    actions.announce_merge(
        ports,
        db,
        scope,
        actor,
        source=source,
        into_id=into_id,
        into_version=into_version + 1,
        moved=moved,
    )
    # The target takes the next version, with a line saying what came in.
    target = actions.record_part(
        ports,
        db,
        scope,
        actor,
        target,
        expected_version=into_version,
        part="merged_from",
        lines=[("merged_from", None, str(ticket_id))],
        at=at,
    )
    return MergeResult(
        source_id=ticket_id,
        into_id=into_id,
        into_version=target.version,
        moved=moved,
    )
