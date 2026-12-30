"""Changing many tickets at once, previewed first.

``preview_bulk`` changes nothing: it says, per ticket, what would change or why
the ticket would be skipped, and returns a key that stands for exactly that
picture. ``apply_bulk`` takes the key back, recomputes the picture and refuses if
anything moved since (so only what was previewed is applied), then runs the real
commands ticket by ticket, so each ticket gets its own version and its own
audit line, event and history, and each answers ``done`` or ``skipped`` with a
reason code.

The core never commits, rolls back or opens a savepoint. "One transaction per
ticket" is therefore the caller's: ``each`` is required, a function that runs the
work it is given inside the application's own savepoint or session and lets an
exception through, so a ticket that fails leaves nothing behind (without it a
refused ticket could keep half its change). Each ticket starts from the version
the preview saw.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.fingerprints import fingerprint_of
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, categories, service
from dotmac_ticketing.contracts import (
    UNSET,
    BulkChange,
    BulkPreview,
    BulkResult,
    BulkRow,
    Holds,
    TicketActor,
    TicketEdit,
)
from dotmac_ticketing.lifecycle import (
    LifecycleClass,
    Status,
    TransitionError,
    check_transition,
)
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.ports import TicketingPorts, ticketing_ports
from dotmac_ticketing.reasons import resolve_reason
from dotmac_ticketing.settings import read_settings
from dotmac_ticketing.vocabulary import UnknownReasonError


def _code(exc: Exception) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).lower()


def _tags(ticket: TenantTicket, change: BulkChange) -> list[str] | None:
    if not (change.add_tags or change.remove_tags):
        return None
    wanted = [t.strip().lower() for t in change.add_tags if t.strip()]
    dropped = {t.strip().lower() for t in change.remove_tags}
    tags = [t for t in (ticket.tags or []) if t.lower() not in dropped]
    tags += [t for t in wanted if t not in tags]
    return tags


def _rights(actor: TicketActor, holds: Holds, change: BulkChange) -> None:
    actions._may(actor, holds, actions.WORK)
    if change.assignee_id is not UNSET or change.team_id is not UNSET:
        actions._may(actor, holds, actions.ADMINISTER)
    if change.status is Status.CANCELLED:
        actions._may(actor, holds, actions.ADMINISTER)


def _ids(db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]) -> list[UUID]:
    ids = list(dict.fromkeys(ticket_ids))
    if not ids:
        raise BadRequestError("no tickets were given")
    limit = read_settings(db, scope=scope).bulk_limit
    if len(ids) > limit:
        raise BadRequestError(f"at most {limit} tickets can be changed at once")
    return ids


def _row(
    db: Session,
    scope: TenantScope,
    ticket: TenantTicket | None,
    ticket_id: UUID,
    change: BulkChange,
) -> BulkRow:
    if ticket is None:
        return BulkRow(ticket_id, 0, refused="not_found")
    if ticket.status == Status.MERGED.value:
        return BulkRow(ticket_id, ticket.version, refused="merged")
    fields: list[str] = []
    try:
        if change.category_code is not UNSET:
            if change.category_code:
                chosen = categories.choose(
                    db, scope, change.category_code, current_id=ticket.category_id
                )
                if chosen.id != ticket.category_id:
                    fields.append("category")
            elif ticket.category_id is not None:
                fields.append("category")
        if change.priority is not UNSET and change.priority.value != ticket.priority:
            fields.append("priority")
        tags = _tags(ticket, change)
        if tags is not None and tags != (ticket.tags or []):
            fields.append("tags")
        if (
            change.assignee_id is not UNSET
            and change.assignee_id != ticket.assigned_to_id
        ):
            fields.append("assignee")
        if change.team_id is not UNSET and change.team_id != ticket.assigned_team_id:
            fields.append("team")
        if change.status is not UNSET:
            target = change.status
            if target is Status.MERGED:
                return BulkRow(ticket_id, ticket.version, refused="use_merge")
            if target.value in read_settings(db, scope=scope).disabled_statuses:
                if target.value != ticket.status:
                    return BulkRow(
                        ticket_id, ticket.version, refused="status_not_in_use"
                    )
            code = None
            if change.reason is not UNSET and (change.reason or "").strip():
                try:
                    code = resolve_reason(db, scope, change.reason, target)
                except UnknownReasonError:
                    return BulkRow(ticket_id, ticket.version, refused="bad_reason")
            if target.value == ticket.status:
                if code is not None and code != ticket.status_reason:
                    fields.append("status")  # a new reason on the same status
            else:
                check_transition(Status(ticket.status), target)
                wanted = read_settings(db, scope=scope)
                no_reason = change.reason is UNSET or not (change.reason or "").strip()
                if no_reason and (
                    (
                        target.lifecycle_class is LifecycleClass.WAITING
                        and wanted.waiting_reason_required
                    )
                    or (target is Status.CANCELLED and wanted.cancel_reason_required)
                ):
                    return BulkRow(ticket_id, ticket.version, refused="reason_needed")
                fields.append("status")
    except TransitionError:
        return BulkRow(ticket_id, ticket.version, refused="transition_not_allowed")
    except BadRequestError as exc:
        return BulkRow(ticket_id, ticket.version, refused=_code(exc))
    return BulkRow(ticket_id, ticket.version, changes=tuple(fields))


def _picture(
    db: Session,
    scope: TenantScope,
    ids: Sequence[UUID],
    change: BulkChange,
) -> tuple[BulkRow, ...]:
    found = service.tickets_by_id(db, scope=scope, ids=ids)
    return tuple(_row(db, scope, found.get(i), i, change) for i in ids)


def _key(actor: TicketActor, change: BulkChange, rows: Sequence[BulkRow]) -> str:
    def part(value: object) -> object:
        return None if value is UNSET else str(getattr(value, "value", value))

    asked = fingerprint_of(
        {
            "actor": [actor.kind, str(actor.party_id), actor.ref],
            "change": [
                part(change.status),
                part(change.reason),
                part(change.priority),
                part(change.assignee_id),
                part(change.team_id),
                part(change.category_code),
                sorted(change.add_tags),
                sorted(change.remove_tags),
            ],
            "rows": [[str(r.ticket_id), list(r.changes), r.refused] for r in rows],
        }
    )
    # A save counter says a ticket moved, not what the request is: the versions
    # the preview saw ride beside the digest, never inside it.
    return asked + ":" + ".".join(str(r.version) for r in rows)


def preview_bulk(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_ids: Sequence[UUID],
    change: BulkChange,
) -> BulkPreview:
    """What would happen, per ticket. Writes nothing, tells no one."""
    _rights(actor, holds, change)
    if change.reason is not UNSET and change.status is UNSET:
        raise BadRequestError("a reason needs a status to go with it")
    ids = _ids(db, scope, ticket_ids)
    rows = _picture(db, scope, ids, change)
    return BulkPreview(preview_key=_key(actor, change, rows), rows=rows)


def _apply_one(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    change: BulkChange,
    ports: TicketingPorts,
    fields: Sequence[str],
    version: int,
) -> None:
    """Runs the commands from the version the preview saw, so a colleague's save
    in between makes this ticket stale (skipped) instead of being overwritten."""

    common = dict(
        scope=scope, actor=actor, holds=holds, ticket_id=ticket_id, ports=ports
    )
    ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert ticket is not None
    edit = {}
    if "category" in fields:
        edit["category_code"] = change.category_code
    if "priority" in fields:
        edit["priority"] = change.priority
    if "tags" in fields:
        edit["tags"] = tuple(_tags(ticket, change) or ())
    if edit:
        version = actions.edit_ticket(
            db, expected_version=version, edit=TicketEdit(**edit), **common
        ).version
    if "assignee" in fields or "team" in fields:
        version = actions.assign(
            db,
            expected_version=version,
            assignee_id=(
                change.assignee_id
                if change.assignee_id is not UNSET
                else ticket.assigned_to_id
            ),
            team_id=change.team_id,
            **common,
        ).version
    if "status" in fields:
        reason = None if change.reason is UNSET else change.reason
        actions.move_by_road(
            db,
            expected_version=version,
            target=change.status,  # type: ignore[arg-type]
            reason=reason,
            **common,
        )


def apply_bulk(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_ids: Sequence[UUID],
    change: BulkChange,
    preview_key: str,
    each: Callable[[Callable[[], None]], None],
    ports: TicketingPorts | None = None,
) -> BulkResult:
    """Applies only what was previewed, per ticket, each with its own version. A
    ticket that cannot take the change is skipped with a code; the others go on."""
    _rights(actor, holds, change)
    ports = ports or ticketing_ports()
    ids = _ids(db, scope, ticket_ids)
    rows = _picture(db, scope, ids, change)
    if _key(actor, change, rows) != preview_key:
        raise BadRequestError(
            "the tickets or the change moved since the preview; preview again"
        )
    # Tickets are worked in id order (the same order as every other command that
    # locks several), and answered in the order asked.
    answered: dict[UUID, BulkRow] = {}
    for row in sorted(rows, key=lambda r: str(r.ticket_id)):
        out = answered
        if row.refused is not None:
            out[row.ticket_id] = row
            continue
        if not row.changes:
            out[row.ticket_id] = BulkRow(
                row.ticket_id, row.version, refused="no_change"
            )
            continue

        def work(row: BulkRow = row) -> None:
            _apply_one(
                db,
                scope=scope,
                actor=actor,
                holds=holds,
                ticket_id=row.ticket_id,
                change=change,
                ports=ports,
                fields=row.changes,
                version=row.version,
            )

        try:
            each(work)
        except ForbiddenError:
            raise
        except (BadRequestError, ConflictError) as exc:
            out[row.ticket_id] = BulkRow(
                row.ticket_id, row.version, row.changes, refused=_code(exc)
            )
            continue
        now = service.get_ticket(db, scope=scope, ticket_id=row.ticket_id)
        out[row.ticket_id] = BulkRow(
            row.ticket_id,
            now.version if now else row.version,
            row.changes,
            done=True,
        )
    return BulkResult(rows=tuple(answered[r.ticket_id] for r in rows))
