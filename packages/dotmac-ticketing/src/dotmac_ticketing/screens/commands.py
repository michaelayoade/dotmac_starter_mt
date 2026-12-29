"""Ticketing's own commands behind the declared actions and forms.

Every write is `actions`: it checks the rights, the guard, the settings and the
version, and writes the history, the audit line and the event, in the caller's
transaction. The status actions are carried by `actions.move_ticket`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_customers import find_customers
from dotmac_files import staff_waiting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import ALREADY_DONE, DONE, Answer, Key
from dotmac_kernel.delivery_dispatch import settle_dispatch
from dotmac_kernel.delivery_models import (
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_requeue import outcome_is_unknown
from dotmac_kernel.doctype_resource import still_offered
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ActionRefused, ListContext, RecordChanged
from dotmac_kernel.notice_road import withdraw_notices
from dotmac_kernel.record_actions import carried_by, carry_out
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_records import (
    BinAlreadyThere,
    BinError,
    BinHeld,
    BinNotFound,
    BinSwitchedOff,
    delete_record,
)

from dotmac_ticketing import (
    TICKET_RECORD_TYPE,
    AssignableQuery,
    Channel,
    CreateTicket,
    Priority,
    StaleTicketVersion,
    TicketActor,
    TicketEdit,
    actions,
    categories,
    confirmation,
    conversation,
    links,
    relations,
    removal_counts,
    service,
    ticketing_ports,
)
from dotmac_ticketing import people as ticket_people
from dotmac_ticketing.contracts import (
    DuplicateProbe,
    FileRef,
    LinkRef,
    MentionTarget,
    RequesterProof,
    RequesterScope,
    TeamQuery,
)
from dotmac_ticketing.lifecycle import TERMINAL_CLASSES, Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketCategory,
    TicketComplaintClass,
)
from dotmac_ticketing.screens import records, views
from dotmac_ticketing.screens.definitions import ABOUT, MOVES, OF_THE_CUSTOMER
from dotmac_ticketing.screens.files import PAGE_RECORD
from dotmac_ticketing.screens.ports import (
    NoAddress,
    carried_answers,
    confirmation_mail,
    customer_messages,
    file_reach,
)
from dotmac_ticketing.settings import read_settings

#: Every refusal a person can meet, by the owner's ``refusal`` code.
REFUSED = {
    code: T(f"tickets.refused.{code}", text)
    for code, text in (
        ("not_found", "This ticket no longer exists"),
        ("needs_reference", "At this level give the regulator's reference"),
        (
            "file_no_sign_in",
            "Nobody signs in for this customer and the file can't go inside the "
            "mail, so it would not reach them",
        ),
        ("no_right", "You do not have the right for this"),
        ("invalid", "These values are not valid"),
        ("transition", "This status change is not allowed"),
        ("closed", "Reopen the ticket before changing it"),
        ("cannot_close", "A ticket in this status cannot be closed"),
        ("merged", "A merged ticket takes no change"),
        ("reason_needed", "Give a reason code"),
        ("reason_unknown", "Choose one of the listed reasons"),
        ("reason_long", "The reason is too long"),
        ("title_empty", "Give a title"),
        ("title_long", "The title is too long"),
        ("category_required", "Choose a category"),
        ("status_unused", "This status is not in use"),
        ("staff_take", "Only staff can take a ticket"),
        ("taken", "Someone else already holds this ticket"),
        ("message_empty", "Write a message"),
        ("message_long", "The message is too long"),
        ("bin_off", "Deleting is switched off"),
        ("bin_held", "This ticket is held and cannot be deleted"),
        ("bin_already", "This ticket is already in the bin"),
        ("bin_refused", "This ticket cannot be deleted"),
        ("same_ticket", "Choose another ticket"),
        ("customer_wrote", "They wrote on it: it stays theirs. Open another"),
        ("no_link_page", "Confirmation links are not set up here"),
        ("no_address", "Nobody's address is known for this ticket"),
        ("nothing_asked", "Nothing is asked of this ticket"),
        ("no_class", "Set the complaint class first"),
    )
}
_WORDS = tuple(REFUSED.values())
_BIN_REFUSALS = (
    (BinNotFound, "not_found"),
    (BinSwitchedOff, "bin_off"),
    (BinHeld, "bin_held"),
    (BinAlreadyThere, "bin_already"),
    (BinError, "bin_refused"),
)


def _refused(exc: Exception) -> ActionRefused:
    return ActionRefused(REFUSED.get(getattr(exc, "refusal", "")) or str(exc))


def _guarded(call: Any) -> None:
    try:
        call()
    except StaleTicketVersion as exc:
        raise RecordChanged(str(exc)) from exc
    except NotFoundError as exc:
        raise ActionRefused(REFUSED["not_found"]) from exc
    except (BadRequestError, ConflictError, ForbiddenError) as exc:
        raise _refused(exc) from exc


def _scope(ctx: ListContext) -> TenantScope:
    return TenantScope(ctx.tenant_id)


def _staff(ctx: ListContext) -> TicketActor:
    return TicketActor.staff(ctx.actor.id)


def _version(ctx: ListContext, ticket_id: UUID) -> int:
    """The ticket's version now, its row locked until the command is saved."""
    ticket = service.get_ticket(
        ctx.db, scope=_scope(ctx), ticket_id=ticket_id, lock=True
    )
    assert ticket is not None  # it is required, so missing has raised
    if Status(ticket.status).lifecycle_class in TERMINAL_CLASSES:
        raise ActionRefused(REFUSED["closed"])
    return ticket.version


def _tags(raw: object) -> tuple[str, ...] | None:
    items = tuple(t.strip() for t in str(raw or "").split(",") if t.strip())
    return items or None


def category_asked(ctx: ListContext) -> bool:
    """Whether a requester has to choose a category."""
    required = read_settings(ctx.db, scope=_scope(ctx)).category_required
    return required in ("requesters", "always")


def portal_reports(ctx: ListContext) -> bool:
    """Whether this company takes faults from the portal."""
    return read_settings(ctx.db, scope=_scope(ctx)).portal_reports


def _category(ctx: ListContext, values: Mapping[str, Any]) -> str | None:
    """The code of the category the form chose."""
    if not (chosen := values.get("category_id")):
        return None
    wanted = UUID(str(chosen))
    return categories.codes_of(ctx.db, _scope(ctx), [wanted]).get(wanted)


def _stop_duplicate(ctx: ListContext, values: Mapping[str, Any]) -> None:
    """Refuse a likely duplicate of the chosen customer's open ticket, where
    the organisation says to."""
    if not values.get("customer"):
        return
    if not read_settings(ctx.db, scope=_scope(ctx)).duplicate_block:
        return
    probe = DuplicateProbe(
        title=values["title"],
        description=values.get("description") or None,
        category_code=_category(ctx, values),
        tags=_tags(values.get("tag_words")) or (),
    )
    customer = UUID(str(values["customer"]))
    for match, ticket in records.alike(ctx, probe, customer):
        if match.likely and ticket.customer_id == customer:
            raise ActionRefused(
                T(
                    "tickets.refused.duplicate",
                    f"A ticket like this is already open: {ticket.number}",
                )
            )


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Open a ticket, about a customer when one is chosen; the subject port
    keeps that link. Returns the id ticketing gave it."""
    made: list[UUID] = []
    channel = values.get("channel")
    _stop_duplicate(ctx, values)

    def call() -> None:
        result = views.open_with_subject(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            command=CreateTicket(
                title=values["title"],
                description=values.get("description") or None,
                priority=Priority(values["priority"])
                if values.get("priority")
                else None,
                category_code=_category(ctx, values),
                channel=Channel(channel) if channel else None,
                tags=_tags(values.get("tag_words")),
            ),
            key=ctx.key,
            subject_id=UUID(str(values["customer"]))
            if values.get("customer")
            else None,
        )
        made.append(result.ticket.id)

    _guarded(call)
    _set_about(ctx, made[0], values)
    return made[0]


def customer_opens(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """A customer opens a ticket of their own account. Whose it is comes from
    the sign-in (the kernel filled ``customer_id``), and what they wrote is kept
    apart from the staff's description."""
    account = UUID(str(values["customer_id"]))
    actor = TicketActor("customer", ctx.actor.id)
    made: list[UUID] = []
    replayed: list[bool] = []

    def call() -> None:
        result = views.open_with_subject(
            ctx.db,
            scope=_scope(ctx),
            actor=actor,
            holds=ctx.can,
            command=CreateTicket(
                title=values["title"],
                # left empty stays empty: the category or a rule may set it
                priority=Priority(values["priority"])
                if values.get("priority")
                else None,
                category_code=_category(ctx, values),
                channel=Channel.WEB,
                # for a customer requester this is the account (tk_0018)
                requested_by_id=account,
                requester_kind="customer",
            ),
            key=f"portal:{record_id}",
            subject_id=account,
            requester=RequesterScope(actor, party_ids=(account,)),
        )
        made.append(result.ticket.id)
        replayed.append(result.replayed)

    _guarded(call)
    if not replayed[0]:  # the same form sent again rewrites nothing
        row = ctx.db.get(TenantTicket, made[0])
        assert row is not None
        row.customer_text = str(values.get("customer_text") or "") or None
        _set_about(ctx, made[0], values)
        ctx.db.flush()
    return made[0]


def _set_about(ctx: ListContext, ticket_id: UUID, values: Mapping[str, Any]) -> None:
    """The records it names; the kernel has checked each one."""
    said = {name: values[name] for name in ABOUT if name in values}
    if not said:
        return
    row = ctx.db.get(TenantTicket, ticket_id)
    assert row is not None
    for name, value in said.items():
        setattr(row, name, UUID(str(value)) if value else None)
    ctx.db.flush()


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """``values`` holds only what the person changed."""
    said: dict[str, Any] = {}
    if "title" in values:
        said["title"] = values["title"]
    if "description" in values:
        said["description"] = values["description"] or None
    if "priority" in values:
        said["priority"] = Priority(values["priority"] or Priority.MEDIUM.value)
    if said:
        _edit(ctx, record_id, TicketEdit(**said))
    elif any(name in values for name in ABOUT):
        _guarded(lambda: _version(ctx, record_id))  # locked, and still open
    _set_about(ctx, record_id, values)


def _edit(ctx: ListContext, record_id: UUID, edit: TicketEdit) -> None:
    _guarded(
        lambda: actions.edit_ticket(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=_version(ctx, record_id),
            edit=edit,
        )
    )


def set_complaint_class(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """File the ticket under one class of the company's list."""
    chosen = ctx.db.get(TicketComplaintClass, UUID(str(values["complaint"])))
    if chosen is None or chosen.tenant_id != ctx.tenant_id or not chosen.active:
        raise ActionRefused(REFUSED["not_found"])
    ticket = service.get_ticket(
        ctx.db, scope=_scope(ctx), ticket_id=record_id, lock=True
    )
    assert ticket is not None  # it is required, so missing has raised
    if ticket.complaint_class_id != chosen.id:
        ticket.complaint_class_id = chosen.id
        ticket.version += 1
        ctx.db.flush()


def _words(text: str) -> list[str]:
    return [w.strip() for w in text.split(",") if w.strip()]


#: ``(fact on the ticket, the setting that lists its choices)``.
RETURN_LISTS = (
    ("return_level", "return_levels"),
    ("return_language", "return_languages"),
    ("return_device", "return_devices"),
)
_RETURN_TEXTS = ("regulator_reference", "regulator_code", "return_remark")


def return_choices(setting: str) -> Callable[[ListContext], list[tuple[str, str]]]:
    def choices(ctx: ListContext) -> list[tuple[str, str]]:
        held = read_settings(ctx.db, scope=_scope(ctx))
        return [(w, w) for w in _words(getattr(held, setting))]

    return choices


def set_return_facts(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """What a regulator's return asks of this complaint. Only what was said is
    replaced; a choice is one of the company's own."""
    held = read_settings(ctx.db, scope=_scope(ctx))
    ticket = service.get_ticket(
        ctx.db, scope=_scope(ctx), ticket_id=record_id, lock=True
    )
    assert ticket is not None  # it is required, so missing has raised
    said: dict[str, str] = {}
    for name, setting in RETURN_LISTS:
        if value := str(values.get(f"new_{name}") or "").strip():
            if value not in _words(getattr(held, setting)):
                raise ActionRefused(REFUSED["not_found"])
            said[name] = value
    for name in _RETURN_TEXTS:
        if value := str(values.get(f"new_{name}") or "").strip():
            said[name] = value
    level = said.get("return_level") or ticket.return_level
    reference = said.get("regulator_reference") or ticket.regulator_reference
    if level in _words(held.return_reference_levels) and not reference:
        raise ActionRefused(REFUSED["needs_reference"])
    before = [getattr(ticket, name) for name in said]
    if before != list(said.values()):
        ticket.return_level = said.get("return_level", ticket.return_level)
        ticket.return_language = said.get("return_language", ticket.return_language)
        ticket.return_device = said.get("return_device", ticket.return_device)
        ticket.regulator_reference = said.get(
            "regulator_reference", ticket.regulator_reference
        )
        ticket.regulator_code = said.get("regulator_code", ticket.regulator_code)
        ticket.return_remark = said.get("return_remark", ticket.return_remark)
        ticket.version += 1
        ctx.db.flush()


def _needs_class(ctx: ListContext, ticket: TenantTicket) -> bool:
    """Whether this ticket's sort, or the sort above it, counts as a complaint
    and no class is set yet."""
    if ticket.complaint_class_id is not None or ticket.category_id is None:
        return False
    sort = ctx.db.get(TicketCategory, ticket.category_id)
    while sort is not None and not sort.counts_as_complaint:
        sort = sort.parent_id and ctx.db.get(TicketCategory, sort.parent_id)
    return sort is not None


def tags(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _edit(ctx, record_id, TicketEdit(tags=_tags(values.get("tag_words"))))


def _assign(ctx: ListContext, record_id: UUID, person: UUID, take: bool) -> None:
    _guarded(
        lambda: actions.assign(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=_version(ctx, record_id),
            assignee_id=person,
            take=take,
        )
    )


def take(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _assign(ctx, record_id, ctx.actor.id, True)


def assign(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _assign(ctx, record_id, UUID(str(values["person"])), False)


def people(ctx: ListContext) -> list[tuple[str, str]]:
    """Who a ticket can be handed to (a bounded list)."""
    found = ticketing_ports().people.assignable(
        ctx.db, _scope(ctx), AssignableQuery(limit=50)
    )
    return [(str(p.party_id), p.display_name) for p in found]


def comment(internal: bool):
    """A reply the customer sees, or an internal note only staff see. Which one is
    fixed by the declaration of the action, never by a value the form carries."""

    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        sent = values.get("with_file")
        reaches = file_reach()
        # said before anything is saved: they would never get this file
        if (
            sent
            and not internal
            and reaches is not None
            and not reaches(ctx.db, ctx.tenant_id, record_id, UUID(str(sent)))
        ):
            raise ActionRefused(REFUSED["file_no_sign_in"])
        _guarded(
            lambda: actions.reply(
                ctx.db,
                proof=None,
                scope=_scope(ctx),
                actor=_staff(ctx),
                holds=ctx.can,
                ticket_id=record_id,
                body=values["body"],
                is_internal=internal,
                key=ctx.key,
                # it follows the answer: internal with a note, the customer's
                # to fetch with a reply
                file_refs=(FileRef(UUID(str(sent))),) if sent else (),
                mentions=(MentionTarget(person_id=UUID(str(values["tell"]))),)
                if values.get("tell")
                else (),
            )
        )

    return command


def waiting_files(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The files added on the ticket's page that no answer has taken."""
    if not ctx.can(actions.WORK):
        return []
    return [
        Suggestion(str(file_id), name)
        for file_id, name in staff_waiting(ctx, PAGE_RECORD, record_id)
    ]


def suggested_customer(ctx: ListContext, record_id: UUID) -> Mapping[str, str]:
    """The one customer the ticket's address or number looks like, shown in the
    box before anything is linked."""
    # every question, or the kernel refuses the opening; both are new answers
    opened = {"customer": "", "why": ""}
    ticket = service.get_ticket(ctx.db, scope=_scope(ctx), ticket_id=record_id)
    if ticket is None:
        return opened
    for way in (ticket.requester_email, ticket.contact_email, ticket.contact_phone):
        found = find_customers(ctx, way, 2) if way else ()
        if len(found) == 1 and found[0].id != str(ticket.customer_id):
            return {**opened, "customer": found[0].id}
    return opened


def _take_back(ctx: ListContext, ticket_id: UUID) -> list[tuple[str, object, object]]:
    """Nothing queued for the earlier customer goes out; what had gone is
    written in the history."""
    found = withdraw_notices(
        ctx.db, ctx.tenant_id, customer_messages(), f"ticket:{ticket_id}:"
    )
    stopped, gone = found.stopped, list(found.gone)
    lost = list(found.not_delivered)
    # the mail that asks them to confirm a fix goes by its own road, and so
    # does an answer that was said in a conversation
    queued: list[tuple[object, str, str]] = [
        (dispatch_id, status, "Asked to confirm the fix (email)")
        for dispatch_id, status in ctx.db.execute(
            sa.select(
                CommunicationDispatch.dispatch_id, CommunicationDispatch.status
            ).where(
                CommunicationDispatch.tenant_id == ctx.tenant_id,
                CommunicationDispatch.idempotency_key.startswith(
                    f"ticket-answer:{ticket_id}:", autoescape=True
                ),
            )
        ).all()
    ]
    read = carried_answers()
    for key, said in () if read is None else read(ctx.db, ctx.tenant_id, ticket_id):
        found_one = (
            ctx.db.execute(
                sa.select(
                    CommunicationDispatch.dispatch_id, CommunicationDispatch.status
                ).where(
                    CommunicationDispatch.tenant_id == ctx.tenant_id,
                    CommunicationDispatch.idempotency_key == key,
                )
            ).first()
            if key
            else None
        )
        if found_one is None:  # nothing queued: it is already in front of them
            gone.append(said)
        else:
            queued.append((found_one[0], found_one[1], said))
    for dispatch_id, status, said in queued:
        if status == DISPATCH_SENT:
            gone.append(said)
        elif status == DISPATCH_DEAD and outcome_is_unknown(
            ctx.db, ctx.tenant_id, dispatch_id
        ):
            gone.append(f"{said}, may have arrived")
        elif status in (DISPATCH_DEAD, DISPATCH_FAILED):
            lost.append(said)
        elif settle_dispatch(ctx.db, ctx.tenant_id, dispatch_id, DISPATCH_SUPPRESSED):
            stopped += 1
    lines: list[tuple[str, object, object]] = []
    if stopped:
        lines.append(("messages_withdrawn", None, stopped))
    if gone:
        lines.append(("messages_already_sent", None, "; ".join(gone)))
    if lost:  # not stopped by this: it had failed before
        lines.append(("messages_not_delivered", None, "; ".join(lost)))
    return lines


def link_customer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Say whose the ticket is. Its service and invoice are looked at again:
    what is not that customer's comes off."""
    customer = str(UUID(str(values["customer"])))
    row = ctx.db.get(TenantTicket, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED["not_found"])
    clear = [
        name
        for name in OF_THE_CUSTOMER
        if (held := getattr(row, name)) is not None
        and not still_offered(ctx, TenantTicket, name, held, customer)
    ]
    _guarded(
        lambda: actions.link_customer(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=row.version,
            customer_id=UUID(customer),
            reason=str(values.get("why") or ""),
            clear=clear,
            taken_back=partial(_take_back, ctx, record_id),
        )
    )


def _merge(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: date | None,
    values: Mapping[str, Any],
) -> Answer:
    into = UUID(str(values["into"]))
    if into == record_id:
        raise ActionRefused(REFUSED["same_ticket"])

    def call() -> None:
        scope = _scope(ctx)
        other = service.get_ticket(ctx.db, scope=scope, ticket_id=into)
        if other is None:
            raise ActionRefused(REFUSED["not_found"])
        relations.merge(
            ctx.db,
            scope=scope,
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=_version(ctx, record_id),
            into_id=into,
            into_version=other.version,
            reason=None,
        )

    _guarded(call)
    return Answer(DONE, record_id, str(ctx.actor.id), ctx.now, Status.MERGED.value)


def move_road(
    db: Any,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Any,
    ticket_id: UUID,
    expected_version: int,
    target: Status,
    reason: str | None = None,
    ports: Any = None,
) -> Any:
    """A status move asked outside the page (bulk, the transition route): the
    same declared action a button presses. What changes no status (another
    reason for waiting) and what no action leads to stay ticketing's command,
    which refuses the second in its own words."""
    held = service.get_ticket(db, scope=scope, ticket_id=ticket_id, lock=True)
    assert held is not None
    codes = [code for code, (to, _label, _right) in MOVES.items() if to is target]
    if (
        not codes
        or held.version != expected_version
        or held.status == target.value
        or actor.party_id is None
    ):
        return actions.move_ticket(
            db,
            scope=scope,
            actor=actor,
            holds=holds,
            ticket_id=ticket_id,
            expected_version=expected_version,
            target=target,
            reason=reason,
            ports=ports,
        )
    now = datetime.now(UTC)
    carry_out(
        ListContext(
            db,
            scope.tenant_id,
            SimpleNamespace(id=actor.party_id),
            str(actor.party_id),
            now,
            permissions=frozenset(
                c
                for c in ("ticketing.read", actions.WORK, actions.ADMINISTER)
                if holds(c)
            ),
            audience=STAFF,
        ),
        TenantTicket,
        codes[0],
        ticket_id,
        key=Key("form", f"{ticket_id}:{expected_version}:{codes[0]}"),
        values={"status_reason": reason or ""},
    )
    moved = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert moved is not None
    db.refresh(moved)
    return moved


def relate(remove: bool):
    """Link two tickets as related or duplicate, or take the link away."""

    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        other = UUID(str(values["other"]))
        if other == record_id:
            raise ActionRefused(REFUSED["same_ticket"])

        def call() -> None:
            scope = _scope(ctx)
            ticket = service.get_ticket(ctx.db, scope=scope, ticket_id=record_id)
            if ticket is None:
                raise ActionRefused(REFUSED["not_found"])
            (relations.unrelate if remove else relations.relate)(
                ctx.db,
                scope=scope,
                actor=_staff(ctx),
                holds=ctx.can,
                ticket_id=record_id,
                expected_version=ticket.version,
                other_id=other,
                kind=str(values.get("relation") or "related"),
                reason=None,
            )

        _guarded(call)

    return command


def ask_confirmation(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Ask the requester whether the fix is accepted, and mail them the link."""
    send = confirmation_mail()
    if send is None:
        raise ActionRefused(REFUSED["no_link_page"])

    def call() -> None:
        scope = _scope(ctx)
        ticket = service.get_ticket(ctx.db, scope=scope, ticket_id=record_id)
        if ticket is None:
            raise ActionRefused(REFUSED["not_found"])
        view = confirmation.ask_confirmation(
            ctx.db,
            scope=scope,
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=ticket.version,
            key=str(ctx.key or uuid4()),
        )
        if view.token is None:
            return  # the same request again: already mailed
        hours = read_settings(ctx.db, scope=scope).confirmation_link_hours
        try:
            send(
                ctx.db,
                ctx.tenant_id,
                record_id,
                view.token,
                view.asked_at + timedelta(hours=hours),
            )
        except NoAddress as exc:
            raise ActionRefused(REFUSED["no_address"]) from exc

    _guarded(call)


def withdraw_confirmation(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _guarded(
        lambda: confirmation.withdraw_confirmation(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=_version(ctx, record_id),
        )
    )


def person(remove: bool):
    """Put a person on a ticket in a role the application declares, or take
    them off."""

    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _guarded(
            lambda: (
                ticket_people.remove_person if remove else ticket_people.add_person
            )(
                ctx.db,
                scope=_scope(ctx),
                actor=_staff(ctx),
                holds=ctx.can,
                ticket_id=record_id,
                expected_version=_version(ctx, record_id),
                role=str(values["role"]),
                person_id=UUID(str(values["who"])),
            )
        )

    return command


def about(remove: bool):
    """What a ticket is about, for the link kinds held here."""

    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _guarded(
            lambda: (links.remove_link if remove else links.add_link)(
                ctx.db,
                scope=_scope(ctx),
                actor=_staff(ctx),
                holds=ctx.can,
                ticket_id=record_id,
                expected_version=_version(ctx, record_id),
                link=LinkRef(str(values["link_kind"]), ref_text=values["value"]),
            )
        )

    return command


def roles(ctx: ListContext) -> list[tuple[str, str]]:
    return [(role, role) for role in ticketing_ports().roles]


def link_kinds(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (kind.code, kind.label)
        for kind in ticketing_ports().link_kinds
        if kind.held_by == "module"
    ]


def delete(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """To the recycle bin, by the bin's own road."""
    try:
        delete_record(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code=TICKET_RECORD_TYPE,
            record_id=record_id,
            actor_id=ctx.actor.id,
            now=ctx.now,
        )
    except BinError as exc:
        code = next(code for kind, code in _BIN_REFUSALS if isinstance(exc, kind))
        raise ActionRefused(REFUSED[code]) from exc


def delete_counts(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, int]:
    return removal_counts(ctx.db, scope=_scope(ctx), ticket_id=UUID(str(record["id"])))


_FINISHING = (Status.RESOLVED, Status.CLOSED)


def _move(target: Status):
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        scope = TenantScope(ctx.tenant_id)
        ticket = service.get_ticket(ctx.db, scope=scope, ticket_id=record_id, lock=True)
        assert ticket is not None  # it is required, so missing has raised
        why = str(values.get("status_reason") or "").strip() or None
        # asked of the person who finishes it; the customer's yes and the
        # silence after it come later and ask nothing
        if target in _FINISHING and _needs_class(ctx, ticket):
            raise ActionRefused(REFUSED["no_class"])
        repeated = ticket.status == target.value and why is None
        moved = actions.move_ticket(
            ctx.db,
            scope=scope,
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=ticket.version,
            target=target,
            reason=why,
        )
        return Answer(
            ALREADY_DONE if repeated else DONE,
            record_id,
            str(ctx.actor.id),
            ctx.now,
            moved.status,
        )

    return run


def _answer_repair(solved: bool):
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        given = ctx.audience != STAFF

        def call() -> None:
            actor = TicketActor("customer", ctx.actor.id) if given else _staff(ctx)
            answer: dict[str, Any] = {
                "scope": _scope(ctx),
                "actor": actor,
                "holds": ctx.can,
                "ticket_id": record_id,
                "expected_version": _version(ctx, record_id),
                "via": "customer" if given else "staff",
                "proof": RequesterProof(record_id, actor) if given else None,
            }
            if solved:
                confirmation.confirm(ctx.db, **answer)
            else:
                note = str(values.get("note") or "").strip() or None
                confirmation.dispute(ctx.db, note=note, **answer)

        _guarded(call)
        status = Status.CLOSED if solved else Status.OPEN
        return Answer(DONE, record_id, str(ctx.actor.id), ctx.now, status.value)

    return run


def _while_asked(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    if (said := plain()) is not None:
        return said
    latest = confirmation._latest(ctx.db, _scope(ctx), record_id, lock=False)
    if latest is None or latest.state != "asked":
        return str(REFUSED["nothing_asked"])
    return None


def wire() -> None:
    """Once, after the module's manifest is built (it declares the actions)."""
    for code, (target, _label, _right) in MOVES.items():
        # each runs as the rule of its action's own command
        carried_by(TenantTicket, code, _move(target), inside=True, moves_value=False)
    carried_by(TenantTicket, "merge", _merge, inside=True, also_locks=("into",))
    for code, solved in (("fix_confirmed", True), ("fix_disputed", False)):
        carried_by(
            TenantTicket,
            code,
            _answer_repair(solved),
            why_not=_while_asked,
            audiences=(CUSTOMER,),
        )
    actions.bind_move_road(move_road)


__all__ = ["REFUSED", "wire"]


def teams(ctx: ListContext) -> list[tuple[str, str]]:
    found = ticketing_ports().people.teams(ctx.db, _scope(ctx), TeamQuery(limit=200))
    return [(str(one.team_id), one.name) for one in found]


def give_to_team(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Give the ticket to a team; whoever holds it keeps it."""
    team = UUID(str(values["team"]))

    def call() -> None:
        version = _version(ctx, record_id)
        held = service.get_ticket(ctx.db, scope=_scope(ctx), ticket_id=record_id)
        assert held is not None
        actions.assign(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=record_id,
            expected_version=version,
            assignee_id=held.assigned_to_id,
            team_id=team,
        )

    _guarded(call)


NOT_YOURS = T("ticketing.comment.not_yours", "Only your own text can be changed")


def _own_comment(ctx: ListContext, comment_id: UUID) -> TenantTicketComment:
    row = ctx.db.get(TenantTicketComment, comment_id)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.author_id != ctx.actor.id
        or row.deleted_at is not None
    ):
        raise ActionRefused(NOT_YOURS)
    return row


def edit_own_comment(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _own_comment(ctx, record_id)
    mentioned = conversation.mentions_of(
        ctx.db, scope=_scope(ctx), comment_ids=[record_id]
    ).get(record_id, ())
    _guarded(
        lambda: conversation.edit_comment(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=row.ticket_id,
            expected_version=_version(ctx, row.ticket_id),
            comment_id=record_id,
            body=str(values["new_text"]),
            mentions=mentioned,
            key=ctx.key,
        )
    )


def remove_own_comment(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _own_comment(ctx, record_id)
    _guarded(
        lambda: conversation.delete_comment(
            ctx.db,
            scope=_scope(ctx),
            actor=_staff(ctx),
            holds=ctx.can,
            ticket_id=row.ticket_id,
            expected_version=_version(ctx, row.ticket_id),
            comment_id=record_id,
        )
    )
