"""Telling the customer about their ticket, and a person who was named on one,
on the messages road (the
``notices`` extra). Importing this module composes it: use
``module_with_notices`` in the app, in place of ``screens.manifest.module``."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_customers import account_contacts, party_of, someone_signs_in
from dotmac_files import (
    STAFF_FILES,
    allow_sending,
    attachment_ref,
    get_file,
    list_file_links,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, EventHandlerSpec
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.delivery_relay import (
    RelayRegistryNotInstalledError,
    UnknownAttachmentKind,
    active_attachment_resolvers,
)
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_template_studio import (
    CONTACT_POINT,
    NOTICE_POINT,
    ContactSource,
    NoticeType,
    get_rule,
    notice_told,
    raise_notice,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, relations
from dotmac_ticketing.contracts import (
    REQUESTER_KINDS,
    CreateTicket,
    TeamMembersQuery,
    TicketActor,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketLinkRow,
)
from dotmac_ticketing.ports import ticketing_ports
from dotmac_ticketing.screens.files import COMMENT_RECORD
from dotmac_ticketing.screens.manifest import module
from dotmac_ticketing.screens.points import OUTAGE_LINK
from dotmac_ticketing.screens.ports import (
    answer_carrier,
    bind_customer_messages,
    bind_file_reach,
)
from dotmac_ticketing.service import tickets_by_id

#: The link kind that says which outage a ticket is of.
_DONE: Final = tuple(
    s.value
    for s in Status
    if s.lifecycle_class.value in ("resolved", "closed", "cancelled")
)

#: The customers' mark of a contact for tickets and visits.
_MARK: Final = "tickets_visits"

MENTIONED: Final = NoticeType(
    code="ticketing.mentioned",
    label="Named on a ticket",
    variables=("number", "subject"),
    audiences=("mentioned",),
    outside=(),
    channels=("screen", "email"),
    sample={"number": "T-1", "subject": "No connection"},
)


def mentioned(event: Any, db: Session) -> None:
    """The relay's handler. A team named is not told: only people."""
    people = [
        UUID(token.removeprefix("person:"))
        for token in event.payload.get("mentions") or ()
        if str(token).startswith("person:")
    ]
    ticket_id = UUID(str(event.payload["ticket_id"]))
    ticket = tickets_by_id(db, scope=TenantScope(event.tenant_id), ids=[ticket_id]).get(
        ticket_id
    )
    if not people or ticket is None:
        return
    raise_notice(
        db,
        event.tenant_id,
        MENTIONED,
        key=f"ticket:{event.payload['comment_id']}:mentioned",
        values={"number": ticket.number, "subject": ticket.title},
        audiences={"mentioned": people},
        about=("ticket", ticket.id),
    )


VISIT_DONE: Final = NoticeType(
    code="ticketing.visit_done",
    label="The visit of a ticket is done",
    variables=("number", "subject"),
    audiences=("handler",),
    outside=(),
    else_right="ticketing.work",
    channels=("screen", "email"),
    sample={"number": "T-1", "subject": "No connection"},
)


VISIT_BACK: Final = NoticeType(
    code="ticketing.visit_sent_back",
    label="Visit of your ticket sent back",
    variables=("number", "subject"),
    audiences=("handler",),
    outside=(),
    else_right="ticketing.work",
    channels=("screen", "email"),
    sample={"number": "T-1", "subject": "No connection"},
)


def visit_back(event: Any, db: Session) -> None:
    """Tell who handles a ticket that its visit was sent back as not good."""
    visit_id = UUID(str(event.payload["visit_id"]))
    for ticket in db.scalars(
        select(TenantTicket).where(
            TenantTicket.tenant_id == event.tenant_id,
            TenantTicket.visit_id == visit_id,
            TenantTicket.assigned_to_id.is_not(None),
        )
    ):
        raise_notice(
            db,
            event.tenant_id,
            VISIT_BACK,
            key=f"ticket:{ticket.id}:visit_back:{event.id}",
            values={"number": ticket.number, "subject": ticket.title},
            audiences={"handler": [ticket.assigned_to_id]},
            about=("ticket", ticket.id),
        )


def visit_done(event: Any, db: Session) -> None:
    """Tell who handles a ticket that its visit is done. Nothing is closed."""
    visit_id = UUID(str(event.payload["visit_id"]))
    # a visit made from a ticket names it; a ticket may also name a visit
    asked_by = TenantTicket.visit_id == visit_id
    if made_from := event.payload.get("ticket_id"):
        asked_by = or_(asked_by, TenantTicket.id == UUID(str(made_from)))
    for ticket in db.scalars(
        select(TenantTicket).where(
            TenantTicket.tenant_id == event.tenant_id,
            asked_by,
            TenantTicket.assigned_to_id.is_not(None),
        )
    ):
        raise_notice(
            db,
            event.tenant_id,
            VISIT_DONE,
            # done a second time, after being sent back, is told again
            key=f"ticket:{ticket.id}:visit:{visit_id}:{event.id}",
            values={"number": ticket.number, "subject": ticket.title},
            audiences={"handler": [ticket.assigned_to_id]},
            about=("ticket", ticket.id),
        )


def _still_waiting(db: Session, tenant_id: UUID, key: str) -> str | None:
    ticket_id = UUID(key.split(":")[1])
    ticket = tickets_by_id(db, scope=TenantScope(tenant_id), ids=[ticket_id]).get(
        ticket_id
    )
    if ticket is None:
        return "gone"
    return None if ticket.status == Status.WAITING_ON_CUSTOMER.value else "moved on"


def _to_customer(code: str, label: str, **more: Any) -> NoticeType:
    return NoticeType(
        code=code,
        label=label,
        variables=("number", "subject"),
        audiences=("customer",),
        outside=("customer",),
        channels=("email",),
        sample={"number": "T-1", "subject": "No connection"},
        contact_mark=_MARK,
        **more,
    )


OPENED: Final = _to_customer("ticketing.opened", "Your ticket is opened")
NEEDS_YOU: Final = _to_customer(
    "ticketing.needs_you",
    "Your ticket waits for you",
    still_valid=_still_waiting,
    must_check=True,
)
SOLVED: Final = _to_customer("ticketing.solved", "Your ticket is solved")
_TEXTS: Final = (
    MessageText(
        OPENED.code,
        "We have your ticket {number}",
        "We have your ticket {number}: {subject}",
    ),
    MessageText(
        NEEDS_YOU.code,
        "Ticket {number} waits for your answer",
        "We need your answer on ticket {number}: {subject}",
    ),
    MessageText(
        SOLVED.code,
        "Ticket {number} is solved",
        "Ticket {number} is solved: {subject}",
    ),
)
_ON_STATUS: Final = {
    Status.WAITING_ON_CUSTOMER.value: NEEDS_YOU,
    Status.RESOLVED.value: SOLVED,
}


def _customer_person(db: Session, tenant_id: UUID, ticket: Any) -> UUID | None:
    if ticket.customer_id is None:
        return None
    return party_of(db, tenant_id, ticket.customer_id)


def recipient_of(db: Session, tenant_id: UUID, ticket: Any) -> UUID | None:
    """Who the answer is mailed to: who opened the ticket, where their sign-in
    sees this account's requests; else the account's own person or company.
    Where nobody opened it (the system did), who asked for it."""
    opener = ticket.opened_by_id or ticket.requested_by_id
    if (
        ticket.customer_id is not None
        and opener is not None
        and someone_signs_in(db, tenant_id, ticket.customer_id, person_id=opener)
    ):
        return opener
    return _customer_person(db, tenant_id, ticket)


def _tell_customer(event: Any, db: Session, notice: NoticeType) -> None:
    ticket_id = UUID(str(event.payload["ticket_id"]))
    ticket = tickets_by_id(db, scope=TenantScope(event.tenant_id), ids=[ticket_id]).get(
        ticket_id
    )
    if ticket is None:
        return
    person = recipient_of(db, event.tenant_id, ticket)
    if person is None:
        return
    raise_notice(
        db,
        event.tenant_id,
        notice,
        # once for each time it happens
        key=f"ticket:{ticket.id}:{notice.code}:{event.payload.get('version', 1)}",
        values={"number": ticket.number, "subject": ticket.title},
        audiences={"customer": [person]},
        about=("ticket", ticket.id),
    )


REOPEN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="customer_reopens_days",
    value_type=SettingValueType.integer,
    default=7,
    label="Days a customer's answer opens a solved ticket again",
    description="Later, their answer makes a new ticket linked to it.",
)

CUSTOMER_WROTE: Final = NoticeType(
    code="ticketing.customer_wrote",
    label="The customer wrote on a ticket",
    variables=("number", "subject"),
    audiences=("handler",),
    outside=(),
    else_right="ticketing.work",
    channels=("screen", "email"),
    sample={"number": "T-1", "subject": "No connection"},
)


def customer_commented(event: Any, db: Session) -> None:
    """The relay's handler for what a requester writes on the ticket."""
    payload = event.payload
    if payload.get("is_internal") or payload.get("author_kind") not in REQUESTER_KINDS:
        return
    written = db.scalar(
        select(TenantTicketComment.created_at).where(
            TenantTicketComment.tenant_id == event.tenant_id,
            TenantTicketComment.id == UUID(str(payload["comment_id"])),
        )
    )
    customer_wrote(
        db,
        event.tenant_id,
        UUID(str(payload["ticket_id"])),
        key=str(payload["comment_id"]),
        written=written,
    )


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _status_since(db: Session, tenant_id: UUID, ticket: Any) -> datetime:
    """When the ticket got the status it has now."""
    moved = db.scalar(
        select(func.max(TenantTicketChange.effective_at)).where(
            TenantTicketChange.tenant_id == tenant_id,
            TenantTicketChange.ticket_id == ticket.id,
            TenantTicketChange.field == "status",
        )
    )
    known = [
        _aware(at)
        for at in (moved, ticket.resolved_at, ticket.closed_at)
        if at is not None
    ]
    return max(known) if known else _aware(ticket.opened_at or ticket.created_at)


def customer_wrote(
    db: Session,
    tenant_id: UUID,
    ticket_id: UUID,
    *,
    key: str,
    written: datetime | None = None,
) -> None:
    """The customer answered. A ticket waiting for them is ours again, a solved
    one opens again for some days and later is followed by a new one, one in work
    or cancelled stays as it is; an answer on a merged one goes to the ticket it
    was merged into. Whoever handles it, else the team, is told. An answer
    written before the ticket got its status changes nothing. ``key``: the
    answer's own id; ``written``: when they wrote it, else now."""
    scope = TenantScope(tenant_id)
    ticket = tickets_by_id(db, scope=scope, ids=[ticket_id]).get(ticket_id)
    if ticket is None:
        return
    number = ticket.number
    seen = {ticket.id}
    while ticket.status == Status.MERGED.value and ticket.merged_into_id:
        kept_id = ticket.merged_into_id
        kept = tickets_by_id(db, scope=scope, ids=[kept_id]).get(kept_id)
        if kept is None or kept.id in seen:
            break
        seen.add(kept.id)
        ticket = kept
    if ticket.number != number:
        number = f"{ticket.number} (written on {number}, merged into it)"
    status = Status(ticket.status)
    system = TicketActor("system", ref="customer_wrote")
    ends = (Status.WAITING_ON_CUSTOMER, Status.RESOLVED, Status.CLOSED)
    stale = (
        written is not None
        and status in ends
        and _aware(written) < _status_since(db, tenant_id, ticket)
    )
    if stale or status not in ends:
        _tell_handler(db, scope, ticket, number, key)
        return
    if status is not Status.WAITING_ON_CUSTOMER:
        days = int(
            resolve_value(db, REOPEN_DAYS.domain, REOPEN_DAYS.key, tenant_id=tenant_id)
        )
        solved = ticket.resolved_at or ticket.closed_at
        at = _aware(written) if written is not None else datetime.now(UTC)
        if solved is not None and at - _aware(solved) > timedelta(days=days):
            _follow_up(db, scope, system, ticket, key)
            return
    actions.move_ticket(
        db,
        scope=scope,
        actor=system,
        holds=lambda _right: False,
        ticket_id=ticket.id,
        expected_version=ticket.version,
        target=Status.OPEN,
    )
    _tell_handler(db, scope, ticket, number, key)


def _follow_up(
    db: Session, scope: TenantScope, system: TicketActor, old: Any, key: str
) -> None:
    """One new ticket for each time the old one was solved, however often they
    write; linked to it, and opened by whoever opened the old one."""
    made = actions.open_ticket(
        db,
        scope=scope,
        actor=system,
        holds=lambda _right: False,
        command=CreateTicket(
            title=old.title,
            description=f"The customer wrote again on ticket {old.number}, "
            "solved a while ago. Read it there.",
            requested_by_id=old.requested_by_id,
            requester_kind=old.requester_kind,
            requester_email=old.requester_email,
        ),
        key=f"followup:{old.id}:{old.close_count}",
    )
    if made.replayed:
        # a later answer on the old one: the new ticket's handler hears it
        _tell_handler(
            db,
            scope,
            made.ticket,
            f"{made.ticket.number} (written on {old.number})",
            key,
        )
        return
    new = made.ticket
    if old.customer_id is not None:
        new = actions.link_customer(
            db,
            scope=scope,
            actor=system,
            holds=lambda _right: False,
            ticket_id=new.id,
            expected_version=new.version,
            customer_id=old.customer_id,
            reason=f"follows ticket {old.number}",
        )
    relations.relate(
        db,
        scope=scope,
        actor=system,
        holds=lambda _right: False,
        ticket_id=new.id,
        expected_version=new.version,
        other_id=old.id,
        kind="related",
        reason="the customer wrote after it was solved",
    )
    row = db.get(TenantTicket, new.id)
    if row is not None:
        row.opened_by_id, row.opener_kind = old.opened_by_id, old.opener_kind
        db.flush()
    _tell_handler(db, scope, old, new.number, f"followup:{old.close_count}")


def _tell_handler(
    db: Session, scope: TenantScope, ticket: Any, number: str, key: str
) -> None:
    """Who handles the ticket, else its team, else the administrators."""
    people = [ticket.assigned_to_id] if ticket.assigned_to_id else []
    if not people and ticket.assigned_team_id:
        people = [
            one.party_id
            for one in ticketing_ports().people.team_members(
                db, scope, TeamMembersQuery(ticket.assigned_team_id)
            )
        ]
    raise_notice(
        db,
        scope.tenant_id,
        CUSTOMER_WROTE,
        key=f"ticket:{ticket.id}:wrote:{key}"[:200],
        values={"number": number, "subject": ticket.title},
        audiences={"handler": people},
        roles=() if people else ("admin",),
        about=("ticket", ticket.id),
    )


def outage_over(db: Session, tenant_id: UUID, incident_id: UUID) -> None:
    """The handlers of the unfinished tickets linked to an outage that is over.
    Nothing is closed."""
    for ticket in db.scalars(
        select(TenantTicket)
        .join(TicketLinkRow, TicketLinkRow.ticket_id == TenantTicket.id)
        .where(
            TenantTicket.tenant_id == tenant_id,
            TicketLinkRow.tenant_id == tenant_id,
            TicketLinkRow.kind == OUTAGE_LINK,
            TicketLinkRow.ref_id == incident_id,
            TenantTicket.status.notin_(_DONE),
        )
    ):
        people = [ticket.assigned_to_id] if ticket.assigned_to_id else []
        raise_notice(
            db,
            tenant_id,
            OUTAGE_OVER,
            key=f"outage:{incident_id}:ticket:{ticket.id}",
            values={"number": ticket.number, "subject": ticket.title},
            audiences={"handler": people},
            roles=() if people else ("admin",),
            about=("ticket", ticket.id),
        )


OUTAGE_OVER: Final = NoticeType(
    code="ticketing.outage_over",
    label="The outage of a ticket is over",
    variables=("number", "subject"),
    audiences=("handler",),
    outside=(),
    else_right="ticketing.work",
    channels=("screen", "email"),
    sample={"number": "T-1", "subject": "No connection"},
)


CARRIES: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="answer_mail_carries",
    value_type=SettingValueType.string,
    default="text",
    label="What the mail about an answer carries",
    description="text: the answer itself. link: words and the address to sign in.",
    allowed={"text", "link"},
)
ANSWER_LINK_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="answer_link_text",
    value_type=SettingValueType.string,
    default="Sign in to read our answer:",
    label="Words before the link to an answer",
    description="Used where the mail carries a link, or a file can't go inside it.",
)
ANSWER_FILE_MB: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="answer_mail_file_megabytes",
    value_type=SettingValueType.integer,
    default=5,
    label="Largest file sent inside the mail (megabytes)",
    description="A larger one is fetched by signing in.",
)
register_specs([CARRIES, ANSWER_LINK_TEXT, ANSWER_FILE_MB, REOPEN_DAYS])

_ANSWERS = LocalizedText("ticketing.settings.answers", "Mail about answers")


def _still_said(db: Session, tenant_id: UUID, key: str) -> str | None:
    comment = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant_id,
            TenantTicketComment.id == UUID(key.split(":")[3]),
        )
    )
    if comment is None or comment.deleted_at is not None:
        return "gone"
    return "moved on" if comment.is_internal else None


ANSWERED: Final = NoticeType(
    code="ticketing.answered",
    label="Your ticket is answered",
    variables=("number", "subject", "answer"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"number": "T-1", "subject": "No connection", "answer": "It is fixed."},
    contact_mark=_MARK,
    still_valid=_still_said,
    must_check=True,
)


def _inside(db: Session, tenant_id: UUID, file_id: UUID) -> bool:
    """Whether the file can go inside the mail itself."""
    stored = get_file(db, scope=TenantScope(tenant_id), file_id=file_id)
    megabytes = resolve_value(db, ANSWER_FILE_MB.domain, ANSWER_FILE_MB.key)
    limit = int(megabytes) * 1024 * 1024
    if stored.use_code != STAFF_FILES.use.code or stored.size_bytes > limit:
        return False
    try:
        active_attachment_resolvers().resolver_for("stored_file")
    except (RelayRegistryNotInstalledError, UnknownAttachmentKind):
        return False
    return True


def _can_open(db: Session, tenant_id: UUID, ticket: Any) -> bool:
    """Whether the one who receives the mail can sign in and see the ticket."""
    person = recipient_of(db, tenant_id, ticket)
    return (
        ticket.customer_id is not None
        and person is not None
        and someone_signs_in(db, tenant_id, ticket.customer_id, person_id=person)
    )


def _mail_of(
    db: Session, tenant_id: UUID, ticket: Any, comment: Any, files: Any
) -> tuple[str, tuple[AttachmentRef, ...]]:
    """What the mail says and carries: the text and the files that fit in it,
    or the words to sign in. Nobody is told to sign in who can't."""
    base = app_address(db, tenant_id)
    words = resolve_value(db, ANSWER_LINK_TEXT.domain, ANSWER_LINK_TEXT.key)
    sign_in = f"{words} {base}".strip()
    # nobody is told to sign in where there is no address to say
    can = bool(base) and _can_open(db, tenant_id, ticket)
    if can and resolve_value(db, CARRIES.domain, CARRIES.key) == "link":
        return sign_in, ()
    inside = [one for one in files if _inside(db, tenant_id, one.file_id)]
    said = comment.body
    if can and len(inside) != len(files):
        said = f"{said}\n\n{sign_in}"
    scope = TenantScope(tenant_id)
    return said, tuple(
        AttachmentRef(
            "stored_file",
            attachment_ref(COMMENT_RECORD, comment.id, one.file_id),
            one.original_filename,
            get_file(db, scope=scope, file_id=one.file_id).content_type,
        )
        for one in inside
    )


def _file_reaches(db: Session, tenant_id: UUID, ticket_id: UUID, file_id: UUID) -> bool:
    """Asked before a reply with a file is saved: would the customer get it."""
    ticket = tickets_by_id(db, scope=TenantScope(tenant_id), ids=[ticket_id]).get(
        ticket_id
    )
    if (
        ticket is None
        or ticket.customer_id is None
        or not get_rule(db, tenant_id, ANSWERED).enabled
        or _can_open(db, tenant_id, ticket)
    ):
        return True
    return _inside(db, tenant_id, file_id)


def _may_carry(
    db: Session, tenant_id: UUID, comment_id: UUID, dispatch_id: UUID
) -> bool:
    """An answer's files go with the mail about that answer, to the customer the
    ticket is still of, while the answer is still one they may see."""
    comment = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant_id,
            TenantTicketComment.id == comment_id,
        )
    )
    if comment is None or comment.deleted_at is not None or comment.is_internal:
        return False
    told = notice_told(db, tenant_id, dispatch_id, ANSWERED.code)
    if told is None or not told.dedupe_key.endswith(f":{comment_id}"):
        return False
    ticket = tickets_by_id(
        db, scope=TenantScope(tenant_id), ids=[comment.ticket_id]
    ).get(comment.ticket_id)
    if ticket is None:
        return False
    person = recipient_of(db, tenant_id, ticket)
    if person is not None and person == told.party_id:
        return True
    return told.party_id in _ticket_contacts(db, tenant_id, ticket.id, _MARK)


def _ticket_contacts(
    db: Session, tenant_id: UUID, ticket_id: UUID, mark: str
) -> list[UUID]:
    """The marked contacts of the account the ticket is of, never of whoever
    opened it."""
    ticket = tickets_by_id(db, scope=TenantScope(tenant_id), ids=[ticket_id]).get(
        ticket_id
    )
    if ticket is None or ticket.customer_id is None:
        return []
    return account_contacts(db, tenant_id, ticket.customer_id, mark)


allow_sending(COMMENT_RECORD, _may_carry)
bind_file_reach(_file_reaches)


def answered(event: Any, db: Session) -> None:
    """A staff answer the customer may see reaches them: in the conversation the
    ticket came from, or else by a message. An internal note never does, and
    nothing goes while this message is switched off."""
    payload = event.payload
    if payload.get("is_internal") or payload.get("author_kind") != "staff":
        return
    tenant_id = event.tenant_id
    scope = TenantScope(tenant_id)
    if not get_rule(db, tenant_id, ANSWERED).enabled:
        return
    ticket_id = UUID(str(payload["ticket_id"]))
    ticket = tickets_by_id(db, scope=scope, ids=[ticket_id]).get(ticket_id)
    comment = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant_id,
            TenantTicketComment.ticket_id == ticket_id,
            TenantTicketComment.id == UUID(str(payload["comment_id"])),
        )
    )
    if ticket is None or comment is None:
        return
    if comment.deleted_at is not None or comment.is_internal:
        return
    files = list_file_links(
        db, scope=scope, record_type=COMMENT_RECORD, record_id=comment.id
    )
    carry = answer_carrier()
    if carry is not None and carry(db, tenant_id, ticket, comment, files):
        return
    person = recipient_of(db, tenant_id, ticket)
    if person is None:
        return
    said, inside = _mail_of(db, tenant_id, ticket, comment, files)
    raise_notice(
        db,
        tenant_id,
        ANSWERED,
        key=f"ticket:{ticket.id}:{ANSWERED.code}:{comment.id}",
        values={"number": ticket.number, "subject": ticket.title, "answer": said},
        audiences={"customer": [person]},
        attachments=inside,
        about=("ticket", ticket.id),
    )


def opened(event: Any, db: Session) -> None:
    _tell_customer(event, db, OPENED)


def moved(event: Any, db: Session) -> None:
    notice = _ON_STATUS.get(str(event.payload.get("to")))
    if notice is not None:
        _tell_customer(event, db, notice)


module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    settings_pages=(
        *module.settings_pages,
        SettingsPageSpec(
            code="ticketing.answers",
            title=_ANSWERS,
            group="ticketing",
            fields=tuple(
                SettingsField("ticketing", spec.key, widget, section="answers")
                for spec, widget in (
                    (CARRIES, "choice"),
                    (ANSWER_LINK_TEXT, "text"),
                    (ANSWER_FILE_MB, "number"),
                    (REOPEN_DAYS, "number"),
                )
            ),
            sections=(SettingsSection("answers", _ANSWERS),),
            read="ticketing.administer",
            manage="ticketing.administer",
        ),
    ),
    words=(*module.words, _ANSWERS),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, MENTIONED),
        Contribution(CONTACT_POINT, ContactSource("ticket", _ticket_contacts)),
        *(Contribution(NOTICE_POINT, one) for one in (OPENED, NEEDS_YOU, SOLVED)),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
        Contribution(NOTICE_POINT, VISIT_DONE),
        Contribution(NOTICE_POINT, CUSTOMER_WROTE),
        Contribution(NOTICE_POINT, OUTAGE_OVER),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    CUSTOMER_WROTE.code,
                    "The customer wrote: ticket {number}",
                    "The customer wrote on ticket {number}: {subject}",
                    channel,
                ),
            )
            for channel in CUSTOMER_WROTE.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    OUTAGE_OVER.code,
                    "The outage is over: ticket {number}",
                    "The outage is over. Solve ticket {number} if its problem is "
                    "gone: {subject}",
                    channel,
                ),
            )
            for channel in OUTAGE_OVER.channels
        ),
        Contribution(NOTICE_POINT, VISIT_BACK),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    VISIT_BACK.code,
                    "The visit of ticket {number} was sent back",
                    "The work of ticket {number} is not done yet: {subject}",
                    channel,
                ),
            )
            for channel in VISIT_BACK.channels
        ),
        Contribution(NOTICE_POINT, ANSWERED),
        Contribution(
            MESSAGE_TEXTS_POINT,
            MessageText(
                ANSWERED.code,
                "An answer on your ticket {number}",
                "About {subject}:\n\n{answer}",
            ),
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    VISIT_DONE.code,
                    "The visit of ticket {number} is done",
                    "The visit of ticket {number} is done: {subject}",
                    channel,
                ),
            )
            for channel in VISIT_DONE.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    MENTIONED.code,
                    "You were named on ticket {number}",
                    "You were named on ticket {number}: {subject}",
                    channel,
                ),
            )
            for channel in MENTIONED.channels
        ),
    ),
    event_handlers=(
        *module.event_handlers,
        EventHandlerSpec(
            event_type="ticketing.comment.added",
            name="ticketing.answer_notice",
            handler="dotmac_ticketing.screens.notices:answered",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="ticketing.comment.added",
            name="ticketing.customer_wrote",
            handler="dotmac_ticketing.screens.notices:customer_commented",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="ticketing.ticket.mentioned",
            name="ticketing.mention_notice",
            handler="dotmac_ticketing.screens.notices:mentioned",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="ticketing.ticket.created",
            name="ticketing.opened_notice",
            handler="dotmac_ticketing.screens.notices:opened",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.sent_back.v1",
            name="ticketing.visit_back_notice",
            handler="dotmac_ticketing.screens.notices:visit_back",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.done.v1",
            name="ticketing.visit_done_notice",
            handler="dotmac_ticketing.screens.notices:visit_done",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="ticketing.ticket.status_changed",
            name="ticketing.status_notice",
            handler="dotmac_ticketing.screens.notices:moved",
            after_absence="nothing",
        ),
    ),
)

# every message of this module that goes to the customer, from its declaration
bind_customer_messages(
    tuple(
        one.entry.code
        for one in module_with_notices.contributions
        if one.point == NOTICE_POINT and "customer" in one.entry.audiences
    )
)

__all__ = [
    "MENTIONED",
    "customer_wrote",
    "mentioned",
    "module_with_notices",
    "outage_over",
    "recipient_of",
]
