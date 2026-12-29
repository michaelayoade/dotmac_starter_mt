"""Replies: editing, removing, mentions and attached files.

Every function runs in the CALLER's save (flush only, never commit, roll back or
open a savepoint of its own) and takes ``scope`` as a keyword, like the commands
in ``actions.py``. ``reply`` itself is in ``actions.py``; it calls ``after_reply``
once the comment is stored.

Rules kept here:

* A comment's visibility is the comment's own ``is_internal`` (a comment saved
  without the value is internal). It is never copied anywhere, so a file attached
  to a comment is as visible as the comment: a file of an internal note is
  internal, and a removed comment shows no file. ``files_of`` is the one read
  that applies the rule.
* Only a staff comment may mention people or teams. A requester's comment takes
  no mentions, and a requester cannot edit, remove or attach.
* An edit keeps the old text in ``ticket_changes`` (item kind ``comment``); the
  row only says that it was edited and when. A removal does the same and marks
  the row; nothing is deleted.
* A mention set is stated whole. Only the mentions that are NEW are told to the
  application (one event), so an edit that keeps the same people tells nobody.
* A merged ticket takes no change.
* Editing or removing a comment raises the ticket's version like any other
  change, by the same compare-and-set, so two writers working from the same
  version cannot both succeed: the later one is refused as stale. Stating a
  mention set raises it only when the set really changed.
* A retry with the same key does nothing twice (no second line, no second event).
  The same key with other text is refused by the kernel's idempotency ledger.

Events and audit lines carry ids and codes only, never text a person typed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import execute_once
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing import service
from dotmac_ticketing.contracts import (
    REQUESTER_KINDS,
    FileRef,
    Holds,
    MentionTarget,
    NameRequest,
    StaleTicketVersion,
    TicketActor,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketMention,
)
from dotmac_ticketing.ports import (
    TICKET_KIND,
    AuditEntry,
    FileVisibility,
    TicketEvent,
    TicketingPorts,
    ticketing_ports,
)

#: What the files port is told a comment is. A ticket's own files use
#: ``ports.TICKET_KIND``.
COMMENT_KIND = "ticket_comment"
#: The line in the history that holds a comment's old text.
HISTORY_FIELD = "comment_body"
HISTORY_ITEM = "comment"

EVENT_MENTIONED = "ticketing.ticket.mentioned"
AUDIT_EDIT = "ticketing.comment.edit"
AUDIT_DELETE = "ticketing.comment.delete"
AUDIT_ATTACH = "ticketing.comment.attach"
AUDIT_MENTIONS = "ticketing.comment.mentions"

#: A safety bound on one call, not a business rule.
MAX_FILES_PER_CALL = 50

_EDIT_SCOPE = "ticketing.comment.edit"
_ATTACH_SCOPE = "ticketing.comment.attach"


# ── shared steps ────────────────────────────────────────────────────────────


def _rules():  # type: ignore[no-untyped-def]
    # ``actions`` imports this module, so its permission rule is reached late.
    from dotmac_ticketing import actions

    return actions


def _now() -> datetime:
    return datetime.now(UTC)


def _quiet(actor: TicketActor) -> bool:
    """An import tells nobody (and a quiet ticket tells nobody): the event still
    says so."""
    return actor.kind == "import"


def _token(target: MentionTarget) -> str:
    if target.person_id is not None:
        return f"person:{target.person_id}"
    return f"team:{target.team_id}"


def _who(actor: TicketActor) -> dict[str, object]:
    return _rules()._who_ids(actor)


def comment_ticket_id(
    db: Session, *, scope: TenantScope, comment_id: UUID
) -> UUID | None:
    """The ticket a comment is on, or None when this tenant has no such comment."""
    return db.scalar(
        select(TenantTicketComment.ticket_id).where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.id == comment_id,
        )
    )


def _audit(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    action: str,
    ticket_id: UUID,
    details: Mapping[str, object],
) -> None:
    ports.recorder.audit(db, scope, AuditEntry(action, ticket_id, actor, details))


def _open_ticket(
    db: Session, scope: TenantScope, ticket_id: UUID, expected_version: int | None
) -> TenantTicket:
    # The ticket row is locked first, before any comment or file, in the same
    # order as a merge, so the two cannot wait on each other (and a change made
    # during a merge is refused as merged instead of being stranded).
    ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id, lock=True)
    assert ticket is not None
    if ticket.status == Status.MERGED.value:
        raise BadRequestError("a merged ticket takes no change")
    if expected_version is not None and ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )
    return ticket


def _raise_version(
    db: Session,
    scope: TenantScope,
    ticket: TenantTicket,
    expected_version: int,
    actor: TicketActor,
    origin: str,
    at: datetime,
) -> None:
    """Compare-and-set the ticket's version (one more), as every change does."""
    service._apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=expected_version,
        values={},
        actor=actor,
        origin=origin,
        reason=None,
        changes=(),
        at=at,
    )


#: The author code of the system note a merge writes on the target. Staff cannot
#: edit or delete it: the files of a merged ticket that must stay hidden are
#: re-homed on it, and removing it would hide them from staff too.
MERGE_NOTE = "merge"


def _not_merge_note(comment: TenantTicketComment) -> None:
    if comment.author_kind == "system" and comment.author_code == MERGE_NOTE:
        raise BadRequestError("a merge note cannot be changed or removed")


def _comment(
    db: Session,
    scope: TenantScope,
    ticket_id: UUID,
    comment_id: UUID,
    *,
    lock: bool = True,
    include_deleted: bool = False,
) -> TenantTicketComment:
    statement = select(TenantTicketComment).where(
        TenantTicketComment.tenant_id == scope.tenant_id,
        TenantTicketComment.ticket_id == ticket_id,
        TenantTicketComment.id == comment_id,
    )
    if not include_deleted:
        statement = statement.where(TenantTicketComment.deleted_at.is_(None))
    if lock:
        statement = statement.with_for_update()
    comment = db.scalar(statement.execution_options(populate_existing=True))
    if comment is None:
        raise NotFoundError("comment was not found on this ticket")
    return comment


def _history_line(
    db: Session,
    *,
    scope: TenantScope,
    ticket: TenantTicket,
    comment: TenantTicketComment,
    actor: TicketActor,
    origin: str,
    old: str | None,
    new: str | None,
    at: datetime,
) -> None:
    db.add(
        TenantTicketChange(
            tenant_id=scope.tenant_id,
            ticket_id=ticket.id,
            field=HISTORY_FIELD,
            old_value=old,
            new_value=new,
            reason=None,
            kind="change",
            effective_at=at,
            recorded_at=at,
            actor_kind=actor.kind,
            actor_id=actor.party_id,
            actor_email=actor.email,
            actor_code=actor.ref,
            origin=origin,
            ticket_version=ticket.version,
            line_no=1,
            item_kind=HISTORY_ITEM,
            item_id=comment.id,
        )
    )
    db.flush()


# ── mentions ────────────────────────────────────────────────────────────────


def _unique(targets: Sequence[MentionTarget]) -> dict[str, MentionTarget]:
    return {_token(t): t for t in targets}


def _sync_mentions(
    db: Session,
    *,
    scope: TenantScope,
    ports: TicketingPorts,
    ticket: TenantTicket,
    comment: TenantTicketComment,
    actor: TicketActor,
    desired: Sequence[MentionTarget],
    at: datetime,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Make the live mentions of a comment exactly ``desired``. Returns the
    tokens added and removed; tells the application only about the added."""
    wanted = _unique(desired)
    if wanted and comment.author_kind != "staff":
        raise BadRequestError("only a staff comment may mention people or teams")
    live = {
        (f"person:{m.person_id}" if m.person_id else f"team:{m.team_id}"): m
        for m in db.scalars(
            select(TicketMention)
            .where(
                TicketMention.tenant_id == scope.tenant_id,
                TicketMention.comment_id == comment.id,
                TicketMention.removed_at.is_(None),
            )
            .with_for_update()
        )
    }
    added = sorted(t for t in wanted if t not in live)
    removed = sorted(t for t in live if t not in wanted)
    if added:
        _require_available(db, scope, ports, [wanted[t] for t in added])
    for token in removed:
        live[token].removed_at = at
    for token in added:
        target = wanted[token]
        db.add(
            TicketMention(
                tenant_id=scope.tenant_id,
                comment_id=comment.id,
                ticket_id=ticket.id,
                person_id=target.person_id,
                team_id=target.team_id,
                added_at=at,
            )
        )
    db.flush()
    if added:
        ports.recorder.emit(
            db,
            scope,
            TicketEvent(
                EVENT_MENTIONED,
                ticket.id,
                {
                    "ticket_id": str(ticket.id),
                    "comment_id": str(comment.id),
                    "mentions": added,
                    "is_internal": bool(comment.is_internal),
                    "quiet": _quiet(actor) or bool(ticket.quiet),
                    **_who(actor),
                },
            ),
        )
    return tuple(added), tuple(removed)


def _require_available(
    db: Session,
    scope: TenantScope,
    ports: TicketingPorts,
    targets: Sequence[MentionTarget],
) -> None:
    """New mentions must name people and teams the application still knows. The
    application answers with the names it has; a missing id is unavailable."""
    unavailable: list[str] = []
    for kind, ids in (
        ("staff", [t.person_id for t in targets if t.person_id is not None]),
        ("team", [t.team_id for t in targets if t.team_id is not None]),
    ):
        if not ids:
            continue
        known = ports.people.names(db, scope, NameRequest(kind, tuple(ids)))  # type: ignore[arg-type]
        unavailable += [
            f"{'person' if kind == 'staff' else kind}:{i}"
            for i in ids
            if i not in known
        ]
    if unavailable:
        raise BadRequestError(
            "these mentioned people or teams are unavailable: "
            + ", ".join(sorted(unavailable))
        )


def set_mentions(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    comment_id: UUID,
    targets: Sequence[MentionTarget],
    ports: TicketingPorts | None = None,
) -> None:
    """State the whole mention set of a comment. Stating the same set again
    changes and tells nothing."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    ports = ports or ticketing_ports()
    ticket = _open_ticket(db, scope, ticket_id, expected_version)
    comment = _comment(db, scope, ticket_id, comment_id)
    at = _now()
    added, removed = _sync_mentions(
        db,
        scope=scope,
        ports=ports,
        ticket=ticket,
        comment=comment,
        actor=actor,
        desired=targets,
        at=at,
    )
    if added or removed:
        _raise_version(db, scope, ticket, expected_version, actor, "set_mentions", at)
        _audit(
            ports,
            db,
            scope,
            actor,
            AUDIT_MENTIONS,
            ticket_id,
            {
                "comment_id": str(comment.id),
                "added": list(added),
                "removed": list(removed),
            },
        )


# ── editing and removing ────────────────────────────────────────────────────


def edit_comment(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    comment_id: UUID,
    body: str,
    mentions: Sequence[MentionTarget],
    key: str,
    ports: TicketingPorts | None = None,
) -> UUID:
    """Change a comment's text and state its whole mention set. The old text goes
    to the history. A retry with the same key returns the same comment and does
    nothing more; the same key with other text or mentions is refused."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    key = rules.clean_key(key)
    ports = ports or ticketing_ports()
    text = body.strip()
    if not text:
        raise BadRequestError("comment must not be empty")
    if len(text) > service._MAX_BODY:
        raise BadRequestError(f"comment must be at most {service._MAX_BODY} characters")
    wanted = _unique(mentions)
    at = _now()
    fingerprint = fingerprint_of(
        {
            "actor": service._fingerprint_actor(actor),
            "ticket_id": str(ticket_id),
            "comment_id": str(comment_id),
            "body": text,
            "mentions": sorted(wanted),
        }
    )

    def operation(session: Session) -> Mapping[str, object]:
        # Inside the once-only step: a retry after success is a replay and is
        # answered before the version is looked at.
        ticket = _open_ticket(session, scope, ticket_id, expected_version)
        comment = _comment(session, scope, ticket_id, comment_id)
        _not_merge_note(comment)
        details: dict[str, object] = {"comment_id": str(comment.id)}
        changed = comment.body != text
        if changed:
            _raise_version(
                session, scope, ticket, expected_version, actor, "edit_comment", at
            )
            _history_line(
                session,
                scope=scope,
                ticket=ticket,
                comment=comment,
                actor=actor,
                origin="edit_comment",
                old=comment.body,
                new=text,
                at=at,
            )
            comment.body = text
            comment.edited_at = at
            comment.edited_by_id = actor.party_id
            details["text_changed"] = True
        added, removed = _sync_mentions(
            session,
            scope=scope,
            ports=ports,
            ticket=ticket,
            comment=comment,
            actor=actor,
            desired=list(wanted.values()),
            at=at,
        )
        if (added or removed) and not changed:
            _raise_version(
                session, scope, ticket, expected_version, actor, "edit_comment", at
            )
        details["mentions_added"] = list(added)
        details["mentions_removed"] = list(removed)
        session.flush()
        _audit(ports, session, scope, actor, AUDIT_EDIT, ticket_id, details)
        return {"comment_id": str(comment.id)}

    outcome = execute_once(
        db,
        tenant_id=scope.tenant_id,
        scope=_EDIT_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )
    return UUID(str(outcome.result["comment_id"]))


def delete_comment(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    comment_id: UUID,
    ports: TicketingPorts | None = None,
) -> None:
    """Remove a comment from view. The text stays in the history, the row says
    when and by whom, its mentions end, and it shows no file. Removing a comment
    that is already removed does nothing, so a retry is safe."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    ports = ports or ticketing_ports()
    ticket = _open_ticket(db, scope, ticket_id, None)  # ticket first, then comment
    comment = _comment(db, scope, ticket_id, comment_id, include_deleted=True)
    _not_merge_note(comment)
    if comment.deleted_at is not None:
        return
    if ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )
    at = _now()
    _raise_version(db, scope, ticket, expected_version, actor, "delete_comment", at)
    _history_line(
        db,
        scope=scope,
        ticket=ticket,
        comment=comment,
        actor=actor,
        origin="delete_comment",
        old=comment.body,
        new=None,
        at=at,
    )
    comment.deleted_at = at
    comment.deleted_by_id = actor.party_id
    # nobody outside is shown a removed comment
    comment.is_internal = True
    for mention in db.scalars(
        select(TicketMention).where(
            TicketMention.tenant_id == scope.tenant_id,
            TicketMention.comment_id == comment.id,
            TicketMention.removed_at.is_(None),
        )
    ):
        mention.removed_at = at
    db.flush()
    _audit(
        ports,
        db,
        scope,
        actor,
        AUDIT_DELETE,
        ticket_id,
        {"comment_id": str(comment.id), "was_internal": bool(comment.is_internal)},
    )


def written_by_requester(
    db: Session, *, scope: TenantScope, ticket: TenantTicket
) -> bool:
    """Whether the requester themself put anything on the ticket."""
    if ticket.opener_kind in REQUESTER_KINDS:
        return True
    found = db.scalar(
        select(TenantTicketComment.id)
        .where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.ticket_id == ticket.id,
            TenantTicketComment.author_kind.in_(sorted(REQUESTER_KINDS)),
        )
        .limit(1)
    )
    return found is not None


def keep_from_requester(
    db: Session, *, scope: TenantScope, ticket: TenantTicket
) -> int:
    """Make everything said so far internal; how many comments that was."""
    shown = db.scalars(
        select(TenantTicketComment)
        .where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.ticket_id == ticket.id,
            TenantTicketComment.is_internal.is_(False),
        )
        .with_for_update()
    ).all()
    for comment in shown:
        comment.is_internal = True
    db.flush()
    return len(shown)


# ── files ───────────────────────────────────────────────────────────────────


def _clean_refs(refs: Sequence[FileRef]) -> list[FileRef]:
    seen: dict[UUID, FileRef] = {}
    for ref in refs:
        seen.setdefault(ref.file_id, ref)
    if not seen:
        raise BadRequestError("at least one file is required")
    if len(seen) > MAX_FILES_PER_CALL:
        raise BadRequestError(f"at most {MAX_FILES_PER_CALL} files at a time")
    return list(seen.values())


def _files_port(ports: TicketingPorts):  # type: ignore[no-untyped-def]
    if ports.files is None:
        raise BadRequestError("this application has not installed the files port")
    return ports.files


def attach_files(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    comment_id: UUID | None,
    refs: Sequence[FileRef],
    key: str,
    ports: TicketingPorts | None = None,
) -> None:
    """Attach files to a comment, or to the ticket itself when ``comment_id`` is
    None. The files port does the storing; who may see a file follows the comment
    (see ``files_of``). A retry with the same key attaches nothing twice."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    key = rules.clean_key(key)
    ports = ports or ticketing_ports()
    files = _files_port(ports)
    clean = _clean_refs(refs)
    fingerprint = fingerprint_of(
        {
            "actor": service._fingerprint_actor(actor),
            "ticket_id": str(ticket_id),
            "comment_id": str(comment_id) if comment_id else None,
            "files": sorted(str(r.file_id) for r in clean),
        }
    )

    def operation(session: Session) -> Mapping[str, object]:
        ticket = _open_ticket(session, scope, ticket_id, expected_version)
        if comment_id is None:
            kind, record = TICKET_KIND, ticket.id
            visibility: FileVisibility = (
                "internal" if ticket.description_internal else "requester"
            )
        else:
            comment = _comment(session, scope, ticket_id, comment_id)
            kind, record = COMMENT_KIND, comment.id
            visibility = "internal" if comment.is_internal else "requester"
        files.attach(session, scope, kind, record, clean, visibility, actor, ticket_id)
        _audit(
            ports,
            session,
            scope,
            actor,
            AUDIT_ATTACH,
            ticket_id,
            {
                "comment_id": str(comment_id) if comment_id else None,
                "files": [str(r.file_id) for r in clean],
            },
        )
        return {"files": len(clean)}

    execute_once(
        db,
        tenant_id=scope.tenant_id,
        scope=_ATTACH_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )


def after_reply(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    comment_id: UUID,
    mentions: Sequence[MentionTarget],
    file_refs: Sequence[FileRef],
    ports: TicketingPorts,
) -> None:
    """Called by ``actions.reply`` once the comment is saved (never for a replay).
    Stores the mentions and the files. A failure fails the whole save, so a reply
    never keeps half of what was asked."""
    if not mentions and not file_refs:
        return
    ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert ticket is not None
    comment = _comment(db, scope, ticket_id, comment_id, lock=False)
    if mentions:
        _sync_mentions(
            db,
            scope=scope,
            ports=ports,
            ticket=ticket,
            comment=comment,
            actor=actor,
            desired=mentions,
            at=comment.created_at,
        )
    if file_refs:
        _files_port(ports).attach(
            db,
            scope,
            COMMENT_KIND,
            comment.id,
            _clean_refs(file_refs),
            "internal" if comment.is_internal else "requester",
            actor,
            ticket.id,
        )


# ── reads ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CommentRevision:
    """One earlier state of a comment: what it said before, and what changed it."""

    at: datetime
    actor_kind: str
    actor_id: UUID | None
    old_text: str | None
    new_text: str | None  #: None for a removal
    origin: str  #: ``edit_comment`` or ``delete_comment``


def comment_history(
    db: Session, *, scope: TenantScope, comment_id: UUID
) -> list[CommentRevision]:
    """Oldest first. Staff reading only: it holds the text of removed comments."""
    rows = db.scalars(
        select(TenantTicketChange)
        .where(
            TenantTicketChange.tenant_id == scope.tenant_id,
            TenantTicketChange.item_kind == HISTORY_ITEM,
            TenantTicketChange.item_id == comment_id,
            TenantTicketChange.field == HISTORY_FIELD,
        )
        .order_by(
            TenantTicketChange.effective_at.asc(),
            TenantTicketChange.ticket_version.asc().nulls_last(),
            TenantTicketChange.id.asc(),
        )
    ).all()
    return [
        CommentRevision(
            r.effective_at, r.actor_kind, r.actor_id, r.old_value, r.new_value, r.origin
        )
        for r in rows
    ]


def mentions_of(
    db: Session, *, scope: TenantScope, comment_ids: Sequence[UUID]
) -> dict[UUID, tuple[MentionTarget, ...]]:
    """The live mentions of each comment, in a stable order."""
    if not comment_ids:
        return {}
    out: dict[UUID, list[MentionTarget]] = {c: [] for c in comment_ids}
    rows = db.scalars(
        select(TicketMention)
        .where(
            TicketMention.tenant_id == scope.tenant_id,
            TicketMention.comment_id.in_(list(comment_ids)),
            TicketMention.removed_at.is_(None),
        )
        .order_by(TicketMention.added_at.asc(), TicketMention.id.asc())
    )
    for row in rows:
        out[row.comment_id].append(
            MentionTarget(person_id=row.person_id, team_id=row.team_id)
        )
    return {c: tuple(v) for c, v in out.items()}


def files_of(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    viewer: Literal["staff", "requester"],
    ports: TicketingPorts | None = None,
) -> dict[UUID | None, tuple[FileRef, ...]]:
    """The files of a ticket, by comment (``None`` holds the ticket's own).

    The visibility rule is here and only here. A removed comment shows no file to
    anybody. A requester sees the files of public comments, and the ticket's own
    files only when its description is not hidden from them. Staff see the rest.
    """
    ports = ports or ticketing_ports()
    files = _files_port(ports)
    ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert ticket is not None
    statement = select(TenantTicketComment.id).where(
        TenantTicketComment.tenant_id == scope.tenant_id,
        TenantTicketComment.ticket_id == ticket_id,
        TenantTicketComment.deleted_at.is_(None),
    )
    if viewer == "requester":
        statement = statement.where(TenantTicketComment.is_internal.is_(False))
    comment_ids = list(db.scalars(statement))
    found: dict[UUID | None, tuple[FileRef, ...]] = {}
    if comment_ids:
        for comment_id, refs in files.list(
            db, scope, COMMENT_KIND, comment_ids
        ).items():
            if refs:
                found[comment_id] = tuple(refs)
    if viewer == "staff" or not ticket.description_internal:
        own = files.list(db, scope, TICKET_KIND, [ticket_id]).get(ticket_id, ())
        if own:
            found[None] = tuple(own)
    return found


def file_visible_to_requester(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    file_id: UUID,
    ports: TicketingPorts | None = None,
) -> bool:
    """Whether a requester of this ticket may open this file."""
    seen = files_of(
        db, scope=scope, ticket_id=ticket_id, viewer="requester", ports=ports
    )
    return any(ref.file_id == file_id for refs in seen.values() for ref in refs)


__all__ = [
    "AUDIT_ATTACH",
    "AUDIT_DELETE",
    "AUDIT_EDIT",
    "AUDIT_MENTIONS",
    "COMMENT_KIND",
    "EVENT_MENTIONED",
    "MAX_FILES_PER_CALL",
    "CommentRevision",
    "after_reply",
    "attach_files",
    "comment_history",
    "delete_comment",
    "edit_comment",
    "file_visible_to_requester",
    "files_of",
    "mentions_of",
    "set_mentions",
]
