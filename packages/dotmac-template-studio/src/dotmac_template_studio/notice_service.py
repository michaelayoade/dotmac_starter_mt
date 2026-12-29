"""Raising notices, the administrator's rule and people's choices.

Every function works in the caller's transaction and never commits. Raising the
same `key` again adds nothing, so an event delivered twice sends one notice. A
message that cannot be made (no address, a template that does not render) is
recorded on its row and never undoes the caller's own change.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel import access_holds
from dotmac_kernel import channels as channel_list
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.delivery import latest_receipt_for_dispatch
from dotmac_kernel.delivery_dispatch import create_dispatch, settle_dispatch
from dotmac_kernel.delivery_models import (
    DELIVERY_ACCEPTED,
    DELIVERY_BOUNCED,
    DELIVERY_COMPLAINT,
    DELIVERY_DELIVERED,
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_PENDING,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDelivery,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.delivery_requeue import (
    RequeueRefused,
    outcome_is_unknown,
    requeue_dead_dispatch,
    requeued_at,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.employment import has_left
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.notice_road import (
    Withdrawn,
    bind_notice_accepted_at,
    bind_notice_held_back,
    bind_notice_road,
    bind_notice_state,
    bind_notice_unreached_since,
    bind_notice_withdrawal,
    event_time,
)
from dotmac_kernel.page_addresses import NoticePage, outside_address, reader_page
from dotmac_kernel.person_now import holders, person_now
from dotmac_kernel.settings_resolver import resolve as resolve_setting
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_template_studio import service
from dotmac_template_studio.models import NoticeMessage, NoticeOptOut, NoticeRule
from dotmac_template_studio.notices import (
    CONTACTS,
    OWN_MONEY,
    SCREEN,
    NoticeChannel,
    NoticeType,
    address_for,
    choosable,
    contact_source,
    deliverable,
    group_choices,
    installed_channels,
    installed_notices,
    people_contacts,
    recipient_source,
    register_notice_contexts,
    starting_text,
    told_to_customers,
)
from dotmac_template_studio.sending import STALE, SUSPENDED, WITHDRAWN
from dotmac_template_studio.settings import LATE_EVENT_DAYS, NO_RIGHT_NOTE

QUEUED: Final[str] = "queued"
NO_ADDRESS: Final[str] = "no_address"
#: A leaver with no private address they confirmed: what it speaks of stays on
#: their record, and HR reads why it went nowhere.
NO_PRIVATE: Final[str] = "no private address"
#: The same for a message they get as a customer.
NO_OWN: Final[str] = "no address of their own"
#: Said on the message's page: a switched-off person is written to nowhere else.
UNCONFIRMED_ONLY: Final[str] = "switched off: no confirmed or staff-written address"
OPTED_OUT: Final[str] = "opted_out"
FAILED: Final[str] = "failed"
SENT: Final[str] = "sent"
NO_RECIPIENT: Final[str] = "no_recipient"
SAME_ADDRESS: Final[str] = "same_address"
#: The longest age limit: ten years.
_MOST_HOURS: Final = 87_600
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@dataclass(frozen=True, slots=True)
class Rule:
    enabled: bool
    channels: Mapping[str, str]
    audiences: tuple[str, ...]
    roles: tuple[str, ...]
    quiet_start: str | None = None
    quiet_end: str | None = None
    may_opt_out: bool = True
    #: None: what the kind declares. 0: never too old.
    stale_after_hours: int | None = None
    #: Groups told besides the roles, ``<kind>:<id>`` (`group_choices`).
    groups: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MessageView:
    notice_code: str
    party_id: UUID | None
    channel: str
    status: str
    reason: str | None
    delivery: str | None
    receipt: str | None
    created_at: datetime


def default_rule(notice: NoticeType) -> Rule:
    return Rule(
        enabled=True,
        channels=dict.fromkeys(notice.channels, notice.default_template_slug),
        # a kind that names a mark is for the marked contacts too
        audiences=notice.audiences + ((CONTACTS,) if notice.contact_mark else ()),
        roles=(),
        may_opt_out=notice.may_opt_out and not notice.warns_of_stop,
    )


def _rule_row(db: Session, tenant_id: UUID, code: str) -> NoticeRule | None:
    return db.scalar(
        select(NoticeRule).where(
            NoticeRule.tenant_id == tenant_id, NoticeRule.notice_code == code
        )
    )


#: Why a message was not made: nobody wrote its text.
NO_TEXT: Final = "no_text"


def get_rule(db: Session, tenant_id: UUID, notice: NoticeType) -> Rule:
    row = _rule_row(db, tenant_id, notice.code)
    if row is None:
        return default_rule(notice)
    return Rule(
        enabled=row.enabled,
        channels=dict(row.channels),
        audiences=tuple(row.audiences),
        roles=tuple(row.roles),
        quiet_start=row.quiet_start,
        quiet_end=row.quiet_end,
        # a warning of a stop always goes: whoever it misses is listed for staff
        may_opt_out=row.may_opt_out and notice.may_opt_out and not notice.warns_of_stop,
        stale_after_hours=row.stale_after_hours,
        groups=tuple(row.groups or ()),
    )


def cannot_send(db: Session, tenant_id: UUID, notice: NoticeType) -> str | None:
    """Why this message would reach nobody, whoever it is for; None: it can go."""
    rule = get_rule(db, tenant_id, notice)
    if not rule.enabled:
        return "it is switched off"
    set_up = choosable(db, tenant_id, installed_channels())
    why = "no sender is set up for it"
    for channel, slug in rule.channels.items():
        if channel not in set_up:
            continue
        try:
            template = service.get_by_slug(db, tenant_id, slug, channel)
        except NotFoundError:
            template = None
        if template is not None and not template.is_active:
            why = "no text is set for it"
            continue
        if template is not None and service.get_published(db, tenant_id, template.id):
            return None
        shipped = starting_text(notice.code, channel)
        if slug == notice.default_template_slug and shipped is not None:
            return None
        why = "no text is set for it"
    return why


def role_choices(db: Session, tenant_id: UUID) -> list[str]:
    return list(
        db.scalars(
            select(Role.slug).where(Role.tenant_id == tenant_id).order_by(Role.slug)
        )
    )


def save_rule(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    rule: Rule,
    *,
    channels: Mapping[str, NoticeChannel],
    actor_party_id: UUID | None,
) -> None:
    register_notice_contexts((notice,))
    for channel, slug in rule.channels.items():
        if channel not in channels:
            raise BadRequestError(f"channel {channel!r} is not available")
        try:
            template = service.get_by_slug(db, tenant_id, slug, channel)
        except NotFoundError:
            # A notice may be saved before its default template is written.
            if slug == notice.default_template_slug:
                continue
            raise BadRequestError(f"no {channel} template {slug!r}") from None
        if template.context != notice.code:
            raise BadRequestError(f"template {slug!r} is not written for this notice")
    offered = set(notice.audiences)
    if notice.contact_mark:
        offered.add(CONTACTS)
    hours = rule.stale_after_hours
    if hours is not None and not 0 <= hours <= _MOST_HOURS:
        raise BadRequestError(f"an age limit is 0 to {_MOST_HOURS} hours")
    unknown = set(rule.audiences) - offered
    if unknown:
        raise BadRequestError(f"unknown audience: {', '.join(sorted(unknown))}")
    unknown = set(rule.roles) - set(role_choices(db, tenant_id))
    if unknown:
        raise BadRequestError(f"unknown role: {', '.join(sorted(unknown))}")
    offered_groups = {value for value, _ in group_choices(db, tenant_id)}
    held = get_rule(db, tenant_id, notice).groups
    # one kept from before stays, though nobody offers it any more
    if set(rule.groups) - offered_groups - set(held):
        raise BadRequestError("unknown group")
    quiet = (rule.quiet_start or None, rule.quiet_end or None)
    if quiet != (None, None) and not all(t and _TIME.fullmatch(t) for t in quiet):
        raise BadRequestError("quiet hours take two times, written HH:MM")
    if notice.no_quiet_hours and quiet != (None, None):
        raise BadRequestError("this notice takes no quiet hours")
    row = _rule_row(db, tenant_id, notice.code)
    if row is None:
        row = NoticeRule(tenant_id=tenant_id, notice_code=notice.code)
        db.add(row)
    row.enabled = rule.enabled
    row.channels = dict(rule.channels)
    row.audiences = list(rule.audiences)
    row.roles = list(rule.roles)
    row.groups = list(rule.groups)
    row.quiet_start, row.quiet_end = quiet
    row.may_opt_out = rule.may_opt_out
    row.stale_after_hours = rule.stale_after_hours
    db.flush()
    about: dict[str, Any] = {
        "tenant_id": tenant_id,
        "action": "template_studio.notice.rule_saved",
        "entity_type": "template_studio.notice_rule",
        "entity_id": str(row.id),
        "details": {"notice": notice.code, "enabled": rule.enabled},
    }
    if actor_party_id is None:
        write_audit_event(db, actor_type="system", **about)
    else:
        write_audit_event(
            db,
            actor_party_id=actor_party_id,
            actor_type="user",
            actor_id=str(actor_party_id),
            **about,
        )


def opted_out(db: Session, tenant_id: UUID, party_id: UUID) -> set[tuple[str, str]]:
    rows = db.execute(
        select(NoticeOptOut.notice_code, NoticeOptOut.channel).where(
            NoticeOptOut.tenant_id == tenant_id,
            NoticeOptOut.party_id == party_id,
        )
    )
    return {(row.notice_code, row.channel) for row in rows}


def preference_rows(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    kinds: Mapping[str, NoticeType],
    channels: Mapping[str, NoticeChannel],
    *,
    customer: bool = False,
) -> list[dict[str, object]]:
    """The (kind, channel) pairs a person may switch off, as they stand: what is
    switched on may be turned off. ``customer``: only what is told to customers."""
    out = opted_out(db, tenant_id, party_id)
    rows: list[dict[str, object]] = []
    for code, notice in kinds.items():
        rule = get_rule(db, tenant_id, notice)
        if not rule.enabled or not rule.may_opt_out:
            continue
        if customer and not told_to_customers(notice):
            continue
        for channel in sorted(rule.channels):
            if channel in channels:
                rows.append(
                    {
                        "code": code,
                        "channel": channel,
                        "label": f"{notice.label} · {channels[channel].label}",
                        "on": (code, channel) not in out,
                    }
                )
    return rows


def set_preferences(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    *,
    offered: Collection[tuple[str, str]],
    wanted: Collection[tuple[str, str]],
) -> None:
    """Store a person's own choices among the `offered` (notice, channel) pairs."""
    rows = {
        (row.notice_code, row.channel): row
        for row in db.scalars(
            select(NoticeOptOut).where(
                NoticeOptOut.tenant_id == tenant_id,
                NoticeOptOut.party_id == party_id,
            )
        )
    }
    for code, channel in offered:
        row = rows.get((code, channel))
        if (code, channel) in wanted:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(
                NoticeOptOut(
                    tenant_id=tenant_id,
                    party_id=party_id,
                    notice_code=code,
                    channel=channel,
                )
            )
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=party_id,
        actor_type="user",
        actor_id=str(party_id),
        action="template_studio.notice.preference_saved",
        entity_type="party",
        entity_id=str(party_id),
    )


def quiet_until(
    now: datetime, start: str | None, end: str | None, zone: str
) -> datetime | None:
    """When the quiet hours holding `now` end, or None if it is not one."""
    if not start or not end or start == end:
        return None
    local = now.astimezone(ZoneInfo(zone))
    clock = local.strftime("%H:%M")
    inside = start <= clock < end if start < end else clock >= start or clock < end
    if not inside:
        return None
    hour, minute = (int(part) for part in end.split(":"))
    until = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if until <= local:
        until += timedelta(days=1)
    return until.astimezone(UTC)


def standing(db: Session, tenant_id: UUID, code: str, prefix: str) -> bool:
    """Whether a message of this code, its key starting with ``prefix``, is
    on its way or sent: then the sender need not say it again. A row for one
    nobody reaches (no address, a shared one, opted out) tells nobody."""
    return (
        db.scalar(
            select(NoticeMessage.id)
            .where(
                NoticeMessage.tenant_id == tenant_id,
                NoticeMessage.notice_code == code,
                NoticeMessage.dedupe_key.startswith(prefix, autoescape=True),
                NoticeMessage.status.in_((QUEUED, SENT)),
            )
            .limit(1)
        )
        is not None
    )


@dataclass(frozen=True, slots=True)
class ToldNotice:
    """Who a message went to (``None``: not a person) and its key."""

    party_id: UUID | None
    dedupe_key: str


def notice_told(
    db: Session, tenant_id: UUID, dispatch_id: UUID, code: str
) -> ToldNotice | None:
    """The message of this code that the dispatch carries.

    Asks no right: the caller asks its own, and gives nothing of it to a page
    without."""
    row = db.execute(
        select(NoticeMessage.party_id, NoticeMessage.dedupe_key).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.dispatch_id == dispatch_id,
            NoticeMessage.notice_code == code,
        )
    ).first()
    return None if row is None else ToldNotice(row.party_id, row.dedupe_key)


def raise_notice(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    *,
    key: str,
    values: Mapping[str, Any],
    audiences: Mapping[str, Sequence[UUID]] | None = None,
    roles: Sequence[str] = (),
    groups: Sequence[tuple[str, UUID]] = (),
    addresses: Sequence[tuple[str, UUID, str]] = (),
    attachments: Sequence[AttachmentRef] = (),
    about: tuple[str, UUID] | None = None,
    stops_on: date | None = None,
    send_at: datetime | None = None,
    now: datetime | None = None,
    reply_to: str = "",
    connection_id: UUID | None = None,
    instead: NoticeType | None = None,
) -> int:
    """Queue `notice` for the people the rule names; returns how many messages
    were made by this call. `key` names the occurrence (`claim:<id>:approved`).

    Besides the named `audiences`: `roles` (role codes), `groups`
    (record kind, id) and `addresses` (record kind, id, slot), the last two read
    by the module that keeps the record. `about` is the record whose marked
    contacts may be told. `stops_on` is the day a warned service stops.
    `send_at` sends later. Attachments go with email. `connection_id` sends by
    that set-up connection alone. `instead` is raised, with the day only, to those
    named here whom a suspension holds back; a notice about the reader's own
    money that names none has the private word."""
    if instead is None and notice.own_money:
        instead = OWN_MONEY
    if not key or len(key) > 200:
        raise ValueError("key must be 1-200 characters")
    audiences = audiences or {}
    unknown = set(audiences) - set(notice.audiences)
    if unknown:
        raise ValueError(f"{notice.code} declares no audience {sorted(unknown)}")
    if send_at is not None and send_at.tzinfo is None:
        raise ValueError("send_at must be timezone-aware")
    if notice.warns_of_stop != (stops_on is not None):
        raise ValueError(f"{notice.code}: a warning of a stop says the day, only it")
    register_notice_contexts((notice,))
    rule = get_rule(db, tenant_id, notice)
    if not rule.enabled:
        # A warning nobody sends is still a person not warned.
        if stops_on is not None:
            _record_nobody(db, tenant_id, notice, key, "switched_off", stops_on)
        return 0
    channels = installed_channels()
    now = now or datetime.now(UTC)
    due = max(send_at or now, now)
    quiet = (
        None
        if notice.no_quiet_hours
        else quiet_until(
            due,
            rule.quiet_start,
            rule.quiet_end,
            service.value_formats(db, tenant_id).timezone,
        )
    )
    later = quiet or (due if due > now else None)
    hours = (
        notice.stale_after_hours
        if rule.stale_after_hours is None
        else rule.stale_after_hours
    )
    not_after = (later or due) + timedelta(hours=hours) if hours else None
    targets, held_back = _targets(
        db,
        tenant_id,
        notice,
        rule,
        audiences=audiences,
        roles=roles,
        groups=groups,
        addresses=addresses,
        about=about,
    )
    made_instead = 0
    if instead is not None:
        named = {person for people in audiences.values() for person in people}
        if held_back & named:
            made_instead = raise_notice(
                db,
                tenant_id,
                instead,
                key=key,
                # the day and nothing of the matter
                values={
                    "day": f"{company_day(db, tenant_id, datetime.now(UTC)):%-d %B}"
                },
                audiences={instead.audiences[0]: sorted(held_back & named, key=str)},
                now=now,
            )
            if not targets:
                return made_instead
    if not targets or not rule.channels:
        reason = "no_channel" if targets else "nobody_named"
        if held_back and not targets:
            reason = "suspended"
        _record_nobody(db, tenant_id, notice, key, reason, stops_on)
        return 0
    happened = event_time()
    late = (
        bool(hours)
        and not notice.late_too
        and happened is not None
        and datetime.now(UTC) - happened
        > timedelta(days=resolve_setting(db, LATE_EVENT_DAYS, tenant_id=tenant_id))
    )
    made = made_instead
    told: set[tuple[str, str]] = set()
    for target in targets:
        party_id, ref = target.party_id, target.ref
        choices: set[tuple[str, str]] = set()
        if party_id is not None and rule.may_opt_out:
            choices = opted_out(db, tenant_id, party_id)
        for channel, slug in sorted(rule.channels.items()):
            if ref is not None and channel == SCREEN:
                continue  # only a person has a screen
            exists = db.scalar(
                select(NoticeMessage.id).where(
                    NoticeMessage.tenant_id == tenant_id,
                    NoticeMessage.notice_code == notice.code,
                    NoticeMessage.dedupe_key == key,
                    NoticeMessage.party_id == party_id
                    if party_id is not None
                    else NoticeMessage.recipient_ref == ref,
                    NoticeMessage.channel == channel,
                )
            )
            if exists is not None:
                continue
            # a bare path: the application's address is not set. It may stand on
            # a screen here; anywhere else it waits for the next look, or goes
            # without the link where the message needs none.
            said = values
            if isinstance(page := values.get("link"), NoticePage):
                said = {**values, "link": _link_for(db, tenant_id, party_id, page)}
            if channel != SCREEN and str(said.get("link") or "").startswith("/"):
                whole = outside_address(db, tenant_id, str(said["link"]))
                if not whole.startswith("/"):
                    said = {**said, "link": whole}
                elif notice.needs_link:
                    continue
                else:
                    said = {**said, "link": ""}
            row = NoticeMessage(
                tenant_id=tenant_id,
                notice_code=notice.code,
                dedupe_key=key,
                party_id=party_id,
                recipient_ref=ref,
                for_customer=target.for_customer,
                stops_on=stops_on,
                channel=channel,
                status=QUEUED,
                not_after=not_after,
                needs_check=notice.still_valid is not None,
                sent_again=0,
            )
            try:
                with conflict_savepoint(db):
                    db.add(row)
                    db.flush()
            except IntegrityError:
                continue  # another transaction raised the same occurrence
            if late:  # listed, not sent
                row.status, row.reason = STALE, "late"
            elif (notice.code, channel) in choices:
                row.status = OPTED_OUT
            elif channel not in channels:
                row.status, row.reason = FAILED, "channel_unavailable"
            else:
                address = _address_of(db, row, channels[channel])
                if not address:
                    row.status = NO_ADDRESS
                    if party_id is not None and (
                        notice.privately
                        or (
                            not _customer_kind(row, notice)
                            and party_id in access_holds.suspended(db, tenant_id)
                        )
                    ):
                        row.reason = NO_PRIVATE
                    elif party_id is not None:
                        if has_left(db, tenant_id, party_id):
                            row.reason = (
                                NO_OWN if _customer_kind(row, notice) else NO_PRIVATE
                            )
                        elif not _active(db, tenant_id, {party_id}):
                            row.reason = UNCONFIRMED_ONLY
                elif (channel, address.strip().lower()) in told:
                    # One address is told one thing once.
                    row.status = SAME_ADDRESS
                elif attachments and not (
                    channel == SCREEN or channel_list.channel(channel).attachments
                ):  # never sent without the files it speaks of
                    row.status, row.reason = WITHDRAWN, "no_files"
                elif channel == SCREEN:
                    told.add((channel, address.lower()))
                    _show(db, row, notice, slug=slug, values=said, at=due)
                else:
                    told.add((channel, address.strip().lower()))
                    _queue(
                        db,
                        row,
                        notice,
                        slug=slug,
                        address=address,
                        values=said,
                        attachments=attachments,
                        later=later,
                        reply_to=reply_to if channel == "email" else "",
                        connection_id=connection_id,
                    )
            made += row.status in (QUEUED, SENT)
            db.flush()
    return made


@dataclass(frozen=True, slots=True)
class _Target:
    party_id: UUID | None
    ref: str | None
    for_customer: bool


def _link_for(
    db: Session, tenant_id: UUID, party_id: UUID | None, page: NoticePage
) -> str:
    """The page for this reader. A staff page only for a staff sign-in with some
    right; a colleague with none reads who to ask; anybody else gets the page
    named for them, or nothing."""
    person = None
    if party_id is not None:
        person = person_now(db, tenant_id, party_id, STAFF)
    if person is not None and (person.all_permissions or person.permissions):
        return reader_page(page, staff=True)
    other = reader_page(page, staff=False)
    if other or person is None or not reader_page(page, staff=True):
        return other
    return str(resolve_setting(db, NO_RIGHT_NOTE, tenant_id=tenant_id))


def _targets(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    rule: Rule,
    *,
    audiences: Mapping[str, Sequence[UUID]],
    roles: Sequence[str],
    groups: Sequence[tuple[str, UUID]],
    addresses: Sequence[tuple[str, UUID, str]],
    about: tuple[str, UUID] | None,
) -> tuple[list[_Target], set[UUID]]:
    """Who is told, and whom a suspension held back. A suspended
    staff member gets nothing that doesn't say ``way_in``, by whatever word
    they were named, and still gets what they are told as an outsider."""
    out = access_holds.suspended(db, tenant_id)
    named = {p for name in rule.audiences for p in audiences.get(name, ())}
    held_back: set[UUID] = set()
    outsiders: set[UUID] = set()
    if not (notice.way_in or notice.privately):
        outsiders = {
            p
            for name in rule.audiences
            if name in (notice.outside or ())
            for p in audiences.get(name, ())
        }
        held_back = named & out - outsiders
        named -= held_back
    ruled = [
        (kind, UUID(record))
        for kind, _, record in (value.partition(":") for value in rule.groups)
        # a kind no longer composed tells nobody, and does not stop the rest
        if recipient_source(kind) is not None
    ]
    for record_type, record_id in (*groups, *ruled):
        source = recipient_source(record_type)
        if source is None or source.members is None:
            raise ValueError(f"no module reads the members of a {record_type!r}")
        members = set(source.members(db, tenant_id, record_id))
        held_back |= members & out
        named.update(members - out)
    contacts = _contacts(
        db, tenant_id, notice, rule, about, audiences.get("customer", ())
    )
    # a customer's marked contact stands in for the staff reader no more than the
    # customer does
    outsiders |= contacts - named
    named.update(contacts)
    bought = {
        p
        for name in rule.audiences
        if name in _CUSTOMER_AUDIENCES
        for p in audiences.get(name, ())
    } - held_back
    customers = _active(db, tenant_id, named) | _customers_still(db, tenant_id, bought)
    holders_of_roles = _holders(db, tenant_id, {*rule.roles, *roles})
    held_back |= holders_of_roles & out
    staff = holders_of_roles - out - customers
    found = [
        *(_Target(p, None, True) for p in sorted(customers, key=str)),
        *(_Target(p, None, False) for p in sorted(staff, key=str)),
    ]
    for record_type, record_id, slot in addresses:
        source = recipient_source(record_type)
        if source is None or source.address is None:
            raise ValueError(f"no module reads an address of a {record_type!r}")
        ref = f"{record_type}:{record_id}:{slot}"
        if len(ref) > 200:
            raise ValueError("a recipient reference is at most 200 characters")
        found.append(_Target(None, ref, True))
    held_back -= customers
    # a customer told of the same thing doesn't stand in for the staff reader
    if held_back and notice.else_right:
        if not any(t.ref is None and t.party_id not in outsiders for t in found):
            told = {t.party_id for t in found}
            found += [
                _Target(person.id, None, False)
                for person in holders(db, tenant_id, notice.else_right)
                if person.id not in told
            ]
    return found, held_back


def _active(db: Session, tenant_id: UUID, named: set[UUID]) -> set[UUID]:
    if not named:
        return set()
    return set(
        db.scalars(
            select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id.in_(named),
                Party.is_active.is_(True),
            )
        )
    )


#: Named by these, a person is written to as a customer.
_CUSTOMER_AUDIENCES: Final = ("customer", "reseller")


def _customers_still(db: Session, tenant_id: UUID, named: set[UUID]) -> set[UUID]:
    """A leaver or a suspended person who is also a customer: switched off for
    staff, still told what a customer is told."""
    if not named:
        return set()
    from dotmac_kernel.portal_auth import person_works

    return set(
        db.scalars(
            select(Party.id).where(
                Party.tenant_id == tenant_id, Party.id.in_(named), person_works()
            )
        )
    )


def _holders(db: Session, tenant_id: UUID, roles: set[str]) -> set[UUID]:
    if not roles:
        return set()
    return set(
        db.scalars(
            select(Party.id)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.party_id == Party.id)
                & (PartyRoleGrant.tenant_id == Party.tenant_id),
            )
            .join(
                Role,
                (Role.id == PartyRoleGrant.role_id)
                & (Role.tenant_id == PartyRoleGrant.tenant_id),
            )
            .where(
                Party.tenant_id == tenant_id,
                Party.is_active.is_(True),
                Role.slug.in_(roles),
            )
        )
    )


def _customer_kind(row: NoticeMessage, notice: NoticeType | None) -> bool:
    """The message's own declaration says it: it names a customer audience,
    and this one is told as that."""
    return bool(
        row.for_customer
        and notice is not None
        and set(notice.audiences) & set(_CUSTOMER_AUDIENCES)
    )


def _address_of(db: Session, row: NoticeMessage, channel: NoticeChannel) -> str | None:
    if row.party_id is not None:
        notice = installed_notices().get(row.notice_code)
        return address_for(
            db,
            row.tenant_id,
            row.party_id,
            channel,
            notice,
            customer=_customer_kind(row, notice),
        )
    record_type, record_id, slot = (row.recipient_ref or "::").split(":", 2)
    source = recipient_source(record_type)
    if source is None or source.address is None:
        return None
    return deliverable(
        source.address(db, row.tenant_id, UUID(record_id), slot, row.channel)
    )


def _contacts(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    rule: Rule,
    about: tuple[str, UUID] | None,
    customers: Sequence[UUID] = (),
) -> set[UUID]:
    """The narrow form: a contact is told only if the kind names a mark, the
    rule has contacts on, and the contact carries the mark. A record whose
    module says its contacts has those only; else those of the customers named
    (a person named in a company's record may have private contacts). The
    customers stay named."""
    if notice.contact_mark is None or CONTACTS not in rule.audiences:
        return set()
    if about is not None and (source := contact_source(about[0])) is not None:
        return set(source.contacts(db, tenant_id, about[1], notice.contact_mark))
    if not customers:
        return set()
    return people_contacts(db, tenant_id, customers, notice.contact_mark)


def _record_nobody(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    key: str,
    reason: str,
    stops_on: date | None,
) -> None:
    """An occurrence that reaches nobody is kept, so staff can see it."""
    row = NoticeMessage(
        tenant_id=tenant_id,
        notice_code=notice.code,
        dedupe_key=key,
        party_id=None,
        channel="",
        status=NO_RECIPIENT,
        reason=reason,
        needs_check=False,
        for_customer=True,
        stops_on=stops_on,
        sent_again=0,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        pass  # already recorded


class _NoText(Exception):
    """Neither the organisation nor the sending module has a text."""


def _rendered(
    db: Session,
    row: NoticeMessage,
    notice: NoticeType,
    slug: str,
    values: Mapping[str, Any],
    *,
    with_html: bool,
) -> service.RenderedTemplate:
    """The organisation's published template; until there is one, the text the
    sending module ships. A template that was taken away puts that text back."""
    try:
        return service.render_published_parts(
            db,
            row.tenant_id,
            slug,
            row.channel,
            values,
            strict=True,
            with_html=with_html,
        )
    except (NotFoundError, ConflictError):
        if slug != notice.default_template_slug or not _unwritten(db, row, slug):
            raise
    text = starting_text(notice.code, row.channel)
    if text is None:
        raise _NoText
    return service.render_starting_text(
        db, row.tenant_id, notice.code, text.subject, text.body, values
    )


def _unwritten(db: Session, row: NoticeMessage, slug: str) -> bool:
    """No template, or one still in draft. One switched off stays off."""
    try:
        template = service.get_by_slug(db, row.tenant_id, slug, row.channel)
    except NotFoundError:
        return True
    return template.is_active and (
        service.get_published(db, row.tenant_id, template.id) is None
    )


def _show(
    db: Session,
    row: NoticeMessage,
    notice: NoticeType,
    *,
    slug: str,
    values: Mapping[str, Any],
    at: datetime,
) -> None:
    """A message on screen keeps its own text and needs no sender."""
    try:
        rendered = _rendered(db, row, notice, slug, values, with_html=False)
    except _NoText:
        row.status, row.reason = FAILED, NO_TEXT
        return
    except (NotFoundError, ConflictError, BadRequestError, ValueError) as exc:
        row.status, row.reason = FAILED, type(exc).__name__
        return
    row.subject = (rendered.subject or notice.label)[:300]
    row.body = rendered.text
    row.visible_at = at
    row.status = SENT


def _identity(row: NoticeMessage) -> str:
    who = str(row.party_id) if row.party_id is not None else row.recipient_ref
    identity = "|".join(
        (row.notice_code, row.dedupe_key, str(who), row.channel)
    ).encode()
    return "notice:" + hashlib.sha256(identity).hexdigest()


def _queue(
    db: Session,
    row: NoticeMessage,
    notice: NoticeType,
    *,
    slug: str,
    address: str,
    values: Mapping[str, Any],
    attachments: Sequence[AttachmentRef],
    later: datetime | None,
    reply_to: str = "",
    connection_id: UUID | None = None,
) -> None:
    try:
        rendered = _rendered(
            db, row, notice, slug, values, with_html=row.channel == "email"
        )
        result = create_dispatch(
            db,
            row.tenant_id,
            idempotency_key=_identity(row),
            on_conflict="return_existing",
            channel=row.channel,
            category=notice.category,
            address=address,
            template_provenance=f"template_studio:{slug}",
            subject=rendered.subject,
            text=rendered.text,
            html=rendered.html,
            attachments=attachments,
            requested_available_at=later,
            headers={"Reply-To": reply_to} if reply_to else None,
            connection_id=connection_id,
        )
    except _NoText:
        row.status, row.reason = FAILED, NO_TEXT
        return
    except (NotFoundError, ConflictError, BadRequestError, ValueError) as exc:
        row.status, row.reason = FAILED, type(exc).__name__
        return
    row.dispatch_id = result.dispatch_id


class CannotSendAgain(BadRequestError):
    """This message is not one that can be sent again."""


def send_again(
    db: Session,
    tenant_id: UUID,
    message_id: UUID,
    *,
    actor_party_id: UUID,
    accept_duplicate: bool = False,
    now: datetime | None = None,
) -> None:
    """Send a message that was given up or refused once more, with the content
    it had. Too old or withdrawn messages are not sent again, and one still
    waiting is left to wait."""
    row = db.scalar(
        select(NoticeMessage)
        .where(NoticeMessage.tenant_id == tenant_id, NoticeMessage.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.dispatch_id is None:
        raise CannotSendAgain("nothing was made that could be sent")
    if row.status in (STALE, SUSPENDED, WITHDRAWN):
        raise CannotSendAgain("this is not to be sent any more")
    if (
        not row.for_customer
        and row.party_id is not None
        and not _active(db, tenant_id, {row.party_id})
    ):
        raise CannotSendAgain("this staff message is for somebody switched off")
    old = db.scalar(
        select(CommunicationDispatch).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == row.dispatch_id,
        )
    )
    if old is None or old.redacted_at is not None:
        raise CannotSendAgain("the content is no longer kept")
    now = now or datetime.now(UTC)
    rule_row = _rule_row(db, tenant_id, row.notice_code)
    declared = installed_notices().get(row.notice_code)
    hours = rule_row.stale_after_hours if rule_row else None
    if hours is None:
        hours = declared.stale_after_hours if declared else 0
    row.not_after = now + timedelta(hours=hours) if hours else None
    if old.status == DISPATCH_DEAD:
        try:
            requeue_dead_dispatch(
                db,
                tenant_id,
                dispatch_id=row.dispatch_id,
                actor_id=str(actor_party_id),
                reason="sent again from the messages page",
                acknowledge_possible_duplicate=accept_duplicate,
            )
        except RequeueRefused as exc:
            raise CannotSendAgain(str(exc)) from exc
    elif old.status == DISPATCH_FAILED:
        channel = installed_channels().get(row.channel)
        address = _address_of(db, row, channel) if channel else None
        if not address:
            raise CannotSendAgain("there is no address to send to")
        try:
            result = create_dispatch(
                db,
                tenant_id,
                idempotency_key=f"{_identity(row)}:{row.sent_again + 1}",
                on_conflict="return_existing",
                channel=old.channel,
                category=old.category,
                address=address,
                template_provenance=old.template_provenance,
                subject=old.subject,
                text=old.text_body,
                html=old.html_body,
                headers=old.headers or None,
                attachments=tuple(AttachmentRef(**a) for a in (old.attachments or ())),
            )
        except (ConflictError, BadRequestError, ValueError) as exc:
            raise CannotSendAgain("the message could not be made again") from exc
        row.dispatch_id = result.dispatch_id
    else:
        raise CannotSendAgain("only a failed message is sent again")
    row.status, row.reason = QUEUED, None
    row.sent_again += 1
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor_party_id,
        actor_type="user",
        actor_id=str(actor_party_id),
        action="template_studio.notice.sent_again",
        entity_type="template_studio.notice_message",
        entity_id=str(row.id),
        details={"accept_duplicate": accept_duplicate},
    )


def recent_messages(
    db: Session, tenant_id: UUID, notice_code: str, *, limit: int = 50
) -> list[MessageView]:
    """Newest messages of one notice type, with dispatch status and the last
    receipt the provider sent."""
    views = []
    for row in db.scalars(
        select(NoticeMessage)
        .where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
        )
        .order_by(NoticeMessage.created_at.desc())
        .limit(limit)
    ):
        delivery = receipt = None
        if row.dispatch_id is not None:
            delivery = db.scalar(
                select(CommunicationDispatch.status).where(
                    CommunicationDispatch.tenant_id == tenant_id,
                    CommunicationDispatch.dispatch_id == row.dispatch_id,
                )
            )
            last = latest_receipt_for_dispatch(
                db, tenant_id, dispatch_id=row.dispatch_id
            )
            receipt = None if last is None else last.status
        views.append(
            MessageView(
                notice_code=row.notice_code,
                party_id=row.party_id,
                channel=row.channel,
                status=row.status,
                reason=row.reason,
                delivery=delivery,
                receipt=receipt,
                created_at=row.created_at,
            )
        )
    return views


def messages_said(
    db: Session, tenant_id: UUID, notice_code: str, keys: Collection[str] | None = None
) -> list[tuple[str, str, str]]:
    """``(key, status, reason)`` of a notice's messages, the oldest first; all of
    them, or those of ``keys``."""
    asked = select(
        NoticeMessage.dedupe_key, NoticeMessage.status, NoticeMessage.reason
    ).where(
        NoticeMessage.tenant_id == tenant_id,
        NoticeMessage.notice_code == notice_code,
    )
    if keys is not None:
        asked = asked.where(NoticeMessage.dedupe_key.in_(list(keys)))
    return [
        (key, status, reason or "")
        for key, status, reason in db.execute(asked.order_by(NoticeMessage.created_at))
    ]


def _bounced(db: Session, tenant_id: UUID, dispatch_id: UUID) -> bool:
    """Whether any report says it came back: a later "delivered" doesn't undo it."""
    return (
        db.scalar(
            select(CommunicationDelivery.id)
            .where(
                CommunicationDelivery.tenant_id == tenant_id,
                CommunicationDelivery.dispatch_id == dispatch_id,
                CommunicationDelivery.status == DELIVERY_BOUNCED,
            )
            .limit(1)
        )
        is not None
    )


def message_state(db: Session, tenant_id: UUID, notice_code: str, key: str) -> str:
    """What became of one occurrence, for the module that raised it: ``""`` while
    it waits, else ``accepted`` (handed over), ``delivered``, ``rejected``,
    ``bounced``, ``failed`` or ``suppressed`` (never to be sent). Several
    channels or people: the best that happened. Of one message a bounce counts
    over having been handed over or delivered."""
    found: set[str] = set()
    for row in db.scalars(
        select(NoticeMessage).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
        )
    ):
        if row.dispatch_id is None:
            if row.status == SENT:
                found.add("delivered")  # shown on screen
            elif row.status in (STALE, SUSPENDED, WITHDRAWN):
                found.add("failed")  # ours: too old or taken back, not refused
            elif row.status != QUEUED:
                found.add("suppressed")
            continue
        receipt = latest_receipt_for_dispatch(
            db, tenant_id, dispatch_id=row.dispatch_id
        )
        status = db.scalar(
            select(CommunicationDispatch.status).where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == row.dispatch_id,
            )
        )
        went = receipt is not None and receipt.status in (
            DELIVERY_ACCEPTED,
            DELIVERY_DELIVERED,
            DELIVERY_COMPLAINT,
        )
        # said again after a bounce, or out of order: it still came back
        if went and status != DISPATCH_PENDING:
            if _bounced(db, tenant_id, row.dispatch_id):
                found.add("bounced")
                continue
        # a waiting message's "failed" receipt is from an earlier try: given up
        # and sent again, or between two tries. It says nothing yet.
        stale = receipt is not None and (status, receipt.status) == (
            "pending",
            "failed",
        )
        if receipt is not None and receipt.response_code == "not_sent":
            found.add("suppressed")  # closed by a person: not a failure
        elif receipt is not None and not stale:
            # one who complains has it
            complained = receipt.status == DELIVERY_COMPLAINT
            found.add("delivered" if complained else receipt.status)
        elif status == "sent":
            found.add("accepted")
        elif status in ("failed", "dead"):
            found.add("failed")
        elif status == "suppressed":
            found.add("suppressed")
        else:
            found.add("")
    for state in (
        "delivered",
        "accepted",
        "",
        "rejected",
        "bounced",
        "failed",
        "suppressed",
    ):
        if state in found:
            return state
    return ""


def _raised(
    db: Session, tenant_id: UUID, notice_code: str, key: str
) -> list[tuple[NoticeMessage, str]]:
    """One occurrence's messages that left this module, each with its state."""
    found = []
    for row in db.scalars(
        select(NoticeMessage).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
        )
    ):
        if row.dispatch_id is None:
            continue
        status = db.scalar(
            select(CommunicationDispatch.status).where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == row.dispatch_id,
            )
        )
        found.append((row, str(status or "")))
    return found


def message_unknown(db: Session, tenant_id: UUID, notice_code: str, key: str) -> bool:
    """Whether one of the occurrence's messages was given up and the provider
    may nevertheless have taken it. Only a person may send such a one again."""
    return any(
        status == DISPATCH_DEAD and outcome_is_unknown(db, tenant_id, row.dispatch_id)
        for row, status in _raised(db, tenant_id, notice_code, key)
    )


def message_unknown_before(
    db: Session, tenant_id: UUID, notice_code: str, key: str, before: datetime
) -> bool:
    """Whether the occurrence is still unknown and nobody has sent it again
    since ``before``. One waiting again is not unknown."""
    for row, status in _raised(db, tenant_id, notice_code, key):
        if status != DISPATCH_DEAD:
            continue
        if not outcome_is_unknown(db, tenant_id, row.dispatch_id):
            continue
        again = requeued_at(db, tenant_id, row.dispatch_id)
        if again is not None and again.tzinfo is None:
            again = again.replace(tzinfo=UTC)
        if again is None or again <= before:
            return True
    return False


def message_never_left(
    db: Session, tenant_id: UUID, notice_code: str, key: str
) -> bool:
    """Whether "send it again" would find something: given up, and no provider
    can have taken it. Reads only."""
    return any(
        status == DISPATCH_DEAD
        and not outcome_is_unknown(db, tenant_id, row.dispatch_id)
        for row, status in _raised(db, tenant_id, notice_code, key)
    )


def send_raised_again(
    db: Session,
    tenant_id: UUID,
    notice_code: str,
    key: str,
    *,
    actor_party_id: UUID,
) -> int:
    """Send again what surely never left: given up before any provider could
    have taken it. One that may have arrived is left for a person. How many."""
    sent = 0
    for row, status in _raised(db, tenant_id, notice_code, key):
        if status != DISPATCH_DEAD:
            continue
        try:
            send_again(db, tenant_id, row.id, actor_party_id=actor_party_id)
        except CannotSendAgain:
            continue
        sent += 1
    return sent


def message_reason(db: Session, tenant_id: UUID, notice_code: str, key: str) -> str:
    """Why one occurrence reached nobody, for the module that raised it: the
    kept reason or status. ``""`` where a message waits or went, or where
    nothing was kept (the message type is switched off)."""
    rows = db.scalars(
        select(NoticeMessage)
        .where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
        )
        .order_by(NoticeMessage.channel)
    ).all()
    if any(row.status in (QUEUED, SENT) for row in rows):
        return ""
    return next((str(row.reason or row.status) for row in rows), "")


def _asked_state(db: Session, tenant_id: UUID, notice_code: str, key: str) -> str:
    """The kernel's question: as `message_state`, and "unknown" for an occurrence
    no message was ever made for."""
    known = db.scalar(
        select(NoticeMessage.id)
        .where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
        )
        .limit(1)
    )
    if known is None:
        return "unknown"
    return message_state(db, tenant_id, notice_code, key)


def message_held_back(db: Session, tenant_id: UUID, notice_code: str, key: str) -> bool:
    """A message made for somebody was held back by a suspension, and none
    waits or went."""
    found = db.scalars(
        select(NoticeMessage.status).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
            NoticeMessage.party_id.is_not(None),
        )
    ).all()
    return SUSPENDED in found and not {QUEUED, SENT} & set(found)


def message_accepted_at(
    db: Session, tenant_id: UUID, notice_code: str, key: str
) -> datetime | None:
    """When the first of one occurrence's messages was accepted (handed over, or
    shown on screen); None: none yet."""
    found: list[datetime] = []
    for row in db.scalars(
        select(NoticeMessage).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key == key,
        )
    ):
        if row.dispatch_id is None:
            if row.status == SENT:
                found.append(row.updated_at)
            continue
        sent = db.scalar(
            select(CommunicationDispatch.terminal_at).where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == row.dispatch_id,
                CommunicationDispatch.status == "sent",
            )
        )
        if sent is not None:
            found.append(sent)
    return min(found, default=None)


#: Without a dispatch only these, and "nobody_named", say that a customer could
#: not be reached; anything else is the company's own doing or ours.
_UNREACHABLE: Final = frozenset({NO_ADDRESS, OPTED_OUT})


def message_unreached_since(
    db: Session,
    tenant_id: UUID,
    notice_code: str,
    key_prefix: str,
    since: datetime | None = None,
) -> datetime | None:
    """The first failure among the occurrences under ``key_prefix``; None where
    one was handed over or still waits, or none failed."""
    rows = db.scalars(
        select(NoticeMessage).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code == notice_code,
            NoticeMessage.dedupe_key.startswith(key_prefix, autoescape=True),
        )
    ).all()
    if since is not None:
        rows = [row for row in rows if _utc(row.created_at) >= since]
    for key in {row.dedupe_key for row in rows}:
        if message_state(db, tenant_id, notice_code, key) in (
            "",
            "accepted",
            "delivered",
        ):
            return None
    failed: list[datetime] = []
    for row in rows:
        # taken back by us, or an event that came too late: never tried
        if row.status == WITHDRAWN or row.reason == "late":
            continue
        if row.dispatch_id is None and not (
            row.status in _UNREACHABLE or row.reason == "nobody_named"
        ):
            continue
        ended = None
        if row.dispatch_id is not None:
            ended = db.scalar(
                select(CommunicationDispatch.terminal_at).where(
                    CommunicationDispatch.tenant_id == tenant_id,
                    CommunicationDispatch.dispatch_id == row.dispatch_id,
                )
            )
        failed.append(_utc(ended or row.created_at))
    return min(failed, default=None)


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def withdraw_raised(
    db: Session,
    tenant_id: UUID,
    codes: Sequence[str],
    key_prefix: str,
    *,
    reason: str = "meant for another customer",
) -> Withdrawn:
    """The kernel's withdrawal road. A message still waiting is never sent; one
    on screen and unread is taken away; what had left or been read is named."""
    stopped, gone, lost = 0, [], []
    rows = db.scalars(
        select(NoticeMessage)
        .where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.notice_code.in_(sorted(codes)),
            NoticeMessage.dedupe_key.startswith(key_prefix, autoescape=True),
        )
        .with_for_update()
    ).all()
    for row in rows:
        notice = installed_notices().get(row.notice_code)
        said = f"{notice.label if notice else row.notice_code} ({row.channel})"
        if row.dispatch_id is None:
            if row.status == SENT and row.read_at is not None:
                gone.append(f"{said}, read")
                continue
            if row.status not in (SENT, QUEUED):
                continue  # it reached nobody
            row.visible_at = None
        elif not settle_dispatch(db, tenant_id, row.dispatch_id, DISPATCH_SUPPRESSED):
            status = db.scalar(
                select(CommunicationDispatch.status).where(
                    CommunicationDispatch.tenant_id == tenant_id,
                    CommunicationDispatch.dispatch_id == row.dispatch_id,
                )
            )
            if status == DISPATCH_SENT:
                gone.append(said)
                continue
            if status in (DISPATCH_DEAD, DISPATCH_FAILED):
                if status == DISPATCH_DEAD and outcome_is_unknown(
                    db, tenant_id, row.dispatch_id
                ):
                    gone.append(f"{said}, may have arrived")
                else:
                    lost.append(said)
                # never to be sent again to the one it was meant for
                row.status, row.reason = WITHDRAWN, reason
                continue
        row.status, row.reason = WITHDRAWN, reason
        stopped += 1
    db.flush()
    return Withdrawn(stopped, tuple(gone), tuple(lost))


__all__ = [
    "FAILED",
    "NO_ADDRESS",
    "NO_RECIPIENT",
    "OPTED_OUT",
    "QUEUED",
    "SAME_ADDRESS",
    "SENT",
    "CannotSendAgain",
    "MessageView",
    "Rule",
    "default_rule",
    "get_rule",
    "message_state",
    "messages_said",
    "message_unknown",
    "opted_out",
    "quiet_until",
    "raise_notice",
    "recent_messages",
    "role_choices",
    "save_rule",
    "send_again",
    "send_raised_again",
    "set_preferences",
]


def _raise_declared(
    db: Session,
    tenant_id: UUID,
    code: str,
    *,
    key: str,
    values: Mapping[str, Any],
    audiences: Mapping[str, Sequence[UUID]],
    stops_on: date | None,
    now: datetime,
) -> int:
    """The kernel's notice road: raise a message by its code."""
    notice = installed_notices().get(code)
    if notice is None:
        return 0
    return raise_notice(
        db,
        tenant_id,
        notice,
        key=key,
        values=values,
        audiences=audiences,
        stops_on=stops_on,
        now=now,
    )


bind_notice_road(_raise_declared)
bind_notice_state(_asked_state)
bind_notice_accepted_at(message_accepted_at)
bind_notice_held_back(message_held_back)
bind_notice_unreached_since(message_unreached_since)
bind_notice_withdrawal(withdraw_raised)
