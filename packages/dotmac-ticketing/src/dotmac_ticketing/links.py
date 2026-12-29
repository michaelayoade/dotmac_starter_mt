"""What a ticket is about: links by kind and id (or short text).

Kinds the module holds are rows in its own table; kinds the application holds
are answered by the link port (so no value lives twice) and cannot be written
here. Every function runs in the CALLER's save (flush only). A change that
changes nothing writes nothing: no version, no history line, no event.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, categories, service
from dotmac_ticketing.contracts import (
    Holds,
    LinkRef,
    MissingNeededLinks,
    TicketActor,
)
from dotmac_ticketing.models import TicketLinkRow
from dotmac_ticketing.ports import TicketingPorts, ticketing_ports


def linked(tenant_id: UUID, ticket_id: UUID, kind: str) -> Any:
    """The question of what of one kind is on a ticket: ``ref_id``,
    ``created_at`` and the link's own ``id``, for a query to join or read."""
    return select(
        TicketLinkRow.ref_id, TicketLinkRow.created_at, TicketLinkRow.id
    ).where(
        TicketLinkRow.tenant_id == tenant_id,
        TicketLinkRow.ticket_id == ticket_id,
        TicketLinkRow.kind == kind,
    )


def _text(link: LinkRef) -> str:
    return f"{link.kind}:{link.ref_id if link.ref_id is not None else link.ref_text}"


def _where(scope: TenantScope, ticket_id: UUID, link: LinkRef) -> list[object]:
    return [
        TicketLinkRow.tenant_id == scope.tenant_id,
        TicketLinkRow.ticket_id == ticket_id,
        TicketLinkRow.kind == link.kind,
        (
            TicketLinkRow.ref_id == link.ref_id
            if link.ref_id is not None
            else TicketLinkRow.ref_text == link.ref_text
        ),
    ]


def _module_kind(ports: TicketingPorts, link: LinkRef) -> None:
    declared = {k.code: k for k in ports.link_kinds}
    kind = declared.get(link.kind)
    if kind is None:
        raise BadRequestError(f"link kind {link.kind!r} is not declared")
    if kind.held_by != "module":
        raise BadRequestError(
            f"links of kind {link.kind!r} are held by the application; change them there"
        )


def add_link(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    link: LinkRef,
    ports: TicketingPorts | None = None,
) -> None:
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    _module_kind(ports, link)
    service.check_link(link)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    if db.scalar(select(TicketLinkRow.id).where(*_where(scope, ticket_id, link))):
        return  # already there: nothing changes
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="links",
        lines=[("link", None, _text(link))],
        at=actions._now(),
    )
    db.add(
        TicketLinkRow(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            ticket_id=ticket_id,
            kind=link.kind,
            ref_id=link.ref_id,
            ref_text=link.ref_text,
            label=link.label,
        )
    )
    db.flush()


def remove_link(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    link: LinkRef,
    ports: TicketingPorts | None = None,
) -> None:
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    _module_kind(ports, link)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    if not db.scalar(select(TicketLinkRow.id).where(*_where(scope, ticket_id, link))):
        return  # not there: nothing changes
    if ticket.category_id is not None:
        # Removing the last link a category needs would leave the ticket short.
        held = categories.held_kinds(db, scope, ticket_id, ports)
        others = db.scalar(
            select(TicketLinkRow.id).where(
                TicketLinkRow.tenant_id == scope.tenant_id,
                TicketLinkRow.ticket_id == ticket_id,
                TicketLinkRow.kind == link.kind,
                TicketLinkRow.id.notin_(
                    select(TicketLinkRow.id).where(*_where(scope, ticket_id, link))
                ),
            )
        )
        if others is None:
            held.discard(link.kind)
        missing = categories.missing_groups(db, scope, ticket.category_id, held)
        if missing:
            raise MissingNeededLinks(missing)
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="links",
        lines=[("link", _text(link), None)],
        at=actions._now(),
    )
    db.execute(delete(TicketLinkRow).where(*_where(scope, ticket_id, link)))
    db.flush()


def links_of(
    db: Session,
    *,
    scope: TenantScope,
    ticket_ids: Sequence[UUID],
    ports: TicketingPorts | None = None,
) -> dict[UUID, tuple[LinkRef, ...]]:
    """Module-held links plus the application's own, from the link port."""
    out: dict[UUID, list[LinkRef]] = {t: [] for t in ticket_ids}
    if not ticket_ids:
        return {}
    rows = db.scalars(
        select(TicketLinkRow)
        .where(
            TicketLinkRow.tenant_id == scope.tenant_id,
            TicketLinkRow.ticket_id.in_(list(ticket_ids)),
        )
        .order_by(TicketLinkRow.created_at, TicketLinkRow.id)
    ).all()
    for row in rows:
        out[row.ticket_id].append(
            LinkRef(row.kind, row.ref_id, row.ref_text, row.label)
        )
    try:
        wired = ports or ticketing_ports()
    except Exception:  # noqa: BLE001 - no ports installed: module links only
        wired = None
    if wired is not None and wired.links is not None:
        for ticket_id, refs in wired.links.links_of(
            db, scope, list(ticket_ids)
        ).items():
            out.setdefault(ticket_id, []).extend(refs)
    return {t: tuple(v) for t, v in out.items()}
