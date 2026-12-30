"""The job that acts on a leaving, and only when a Super administrator has
switched it on. A leaving acts once, after the last day by the company's day.
More leavings than the stop allows are held, not closed, until a person has
looked, and it lasts until one has. While it is in force a Super administrator
is neither closed nor held, only named. Otherwise a Super administrator is
closed as inside one application, and a suspension over there holds one too,
never the last one."""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import access_holds
from dotmac_kernel.display import company_zone
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import (
    ExternalIdentityBinding,
    Party,
    Tenant,
    UserCredential,
)
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.role_rights import (
    GIVE_ROLES,
    active_with,
    has_super_role,
    super_administrators,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select

from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.access.service import SystemClose, close_leaver
from dotmac_staff_workspace.staff_feed.records import StaffClosing, StaffOffer

STOP: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("auth"),
    key="staff_feed_stop",
    value_type=SettingValueType("integer"),
    default=5,
    label="Leavers closed by themselves before the rest are held",
    description="Counted over the hours below, from every connection together. "
    "While anybody is held, new leavers are held too.",
)
WINDOW: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("auth"),
    key="staff_feed_stop_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Hours those leavers are counted over",
)
REMIND: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("auth"),
    key="staff_feed_remind_days",
    value_type=SettingValueType("integer"),
    default=1,
    label="Days between reminders while somebody waits for an answer",
)
register_specs([STOP, WINDOW, REMIND])

_HELD_REASON: Final = "Held: many leavers at once, waiting for a person"
_PAUSE_REASON: Final = "Suspended in the other application"


def _notice(code: str, label: str) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"staff_workspace.staff_feed_{code}",
        label=label,
        variables=("name",),
        audiences=("super_administrators",),
        outside=(),
        sample={"name": "Ada Obi"},
    )


HELD: Final = _notice("held", "A leaver's sign-in is held until somebody looks")
NOT_CLOSED: Final = _notice("not_closed", "A leaver's access could not be closed")
SUPER_LEFT: Final = _notice("super_left", "A leaver still holds Super administrator")
GONE: Final = _notice("gone", "A linked staff member is no longer on the other list")
SUPER_NAMED: Final = _notice(
    "super_named", "A Super administrator named as leaving or suspended waits"
)
NOT_SUSPENDED: Final = _notice("not_suspended", "A suspension could not be applied")
LIFTED: Final = _notice(
    "lifted", "A held sign-in is back: the other app says they are still there"
)
NOTICES: Final = (
    HELD,
    NOT_CLOSED,
    SUPER_LEFT,
    GONE,
    SUPER_NAMED,
    NOT_SUSPENDED,
    LIFTED,
)
TEXTS: Final = tuple(
    MessageText(notice.code, subject, body, channel)
    for notice, subject, body in (
        (
            HELD,
            "Sign-in held: {name}",
            "{name} is on the other application's leaving list and is held until "
            "somebody looks.",
        ),
        (
            NOT_CLOSED,
            "Access not closed: {name}",
            "{name} has left and their access could not be closed. Close it by hand.",
        ),
        (
            SUPER_LEFT,
            "Still a Super administrator: {name}",
            "{name} has left and still holds Super administrator. Another Super "
            "administrator has to take it away.",
        ),
        (
            GONE,
            "No longer on the other list: {name}",
            "{name} is linked here and is no longer on the other application's list.",
        ),
        (
            SUPER_NAMED,
            "Super administrator waiting: {name}",
            "{name}, a Super administrator, is named as leaving or suspended and "
            "waits for a person.",
        ),
        (
            NOT_SUSPENDED,
            "Suspension not applied: {name}",
            "The suspension of {name} could not be applied here.",
        ),
        (
            LIFTED,
            "Sign-in back: {name}",
            "The held sign-in of {name} is back: the other application says they "
            "are still there.",
        ),
    )
    for channel in notice.channels
)


def tell(
    db: Any,
    tenant_id: UUID,
    notice: NoticeDeclaration,
    offer: StaffOffer,
    period: object,
) -> None:
    """Super administrators and whoever gives roles, never the person spoken of;
    once per ``period``."""
    who = super_administrators(db, tenant_id) | active_with(db, tenant_id, GIVE_ROLES)
    who -= {offer.user_party_id}
    raise_notice(
        db,
        tenant_id,
        notice.code,
        key=f"{notice.code}:{offer.id}:{period}",
        values={"name": offer.name},
        audiences={"super_administrators": sorted(who)},
        now=datetime.now(UTC),
    )


def automatic(db: Any, tenant_id: UUID) -> bool:
    return bool(
        db.scalar(
            select(StaffClosing.automatic).where(StaffClosing.tenant_id == tenant_id)
        )
    )


def key_of(offer: StaffOffer) -> str:
    """One leaving of one period of employment: a corrected last day is the same
    leaving."""
    return str(offer.period)


#: How connections are read, given by ``feed`` where the integrator is composed:
#: which connections' word counts, and what one calls its application.
_INTEGRATOR: list[
    tuple[
        Callable[[Any, UUID], set[UUID]],
        Callable[[Any, UUID, UUID], str],
        Callable[[Any, UUID, UUID], bool],
    ]
] = []


def install_integrator(
    in_use: Callable[[Any, UUID], set[UUID]],
    source_of: Callable[[Any, UUID, UUID], str],
    whole: Callable[[Any, UUID, UUID], bool],
) -> None:
    _INTEGRATOR[:] = [(in_use, source_of, whole)]


def source_of(db: Any, tenant_id: UUID, installation_id: UUID) -> str:
    """What a connection calls its application."""
    name = _INTEGRATOR[0][1](db, tenant_id, installation_id) if _INTEGRATOR else ""
    return name or "another_app"


def known_whole(db: Any, tenant_id: UUID, installation_id: UUID) -> bool:
    """Whether that connection's staff list is known to be all here. Without the
    integrator it never is."""
    return bool(_INTEGRATOR) and _INTEGRATOR[0][2](db, tenant_id, installation_id)


def in_use(db: Any, tenant_id: UUID) -> set[UUID]:
    """The connections whose word counts: not a replaced or switched-off one.
    Without the integrator there is none, and nothing is acted on."""
    return _INTEGRATOR[0][0](db, tenant_id) if _INTEGRATOR else set()


def leaving(offer: StaffOffer, today: date) -> bool:
    """The last day is over. With no day said, nothing closes."""
    return (
        offer.standing != "gone"
        and offer.last_day is not None
        and offer.last_day < today
    )


def still_here(offer: StaffOffer, today: date) -> bool:
    """Also with a leaving ordered whose last day is still to come."""
    return offer.standing != "gone" and not leaving(offer, today)


def today_of(db: Any, tenant_id: UUID, now: datetime) -> date:
    return now.astimezone(company_zone(db, tenant_id)).date()


def _signs_in(db: Any, tenant_id: UUID, party_id: UUID) -> bool:
    return any(
        db.scalar(
            select(model.id)
            .where(model.tenant_id == tenant_id, model.party_id == party_id)
            .limit(1)
        )
        for model in (UserCredential, ExternalIdentityBinding)
    )


def _word_of(db: Any, offer: StaffOffer) -> SystemClose:
    """What is recorded in place of a person."""
    return SystemClose(
        source_application=source_of(db, offer.tenant_id, offer.installation_id),
        connection_id=offer.installation_id,
        version=str(offer.sent_version),
        last_day=offer.last_day or date.min,
        linked_by=offer.linked_by,
    )


def done(offer: StaffOffer, now: datetime) -> None:
    offer.acted_for, offer.acted_at, offer.held_at = key_of(offer), now, None


def offers_of(
    db: Any, tenant_id: UUID, user: UUID, *, lock: bool = True
) -> list[StaffOffer]:
    """Every record another application has for this user. A preview reads
    without locks: it can't take any."""
    query = select(StaffOffer).where(
        StaffOffer.tenant_id == tenant_id,
        StaffOffer.user_party_id == user,
    )
    return list(db.scalars(query.with_for_update() if lock else query))


def settle(db: Any, offer: StaffOffer, now: datetime) -> None:
    """One person's leaving is dealt with once, however many records say it."""
    for one in offers_of(db, offer.tenant_id, offer.user_party_id):
        if one.id == offer.id or one.last_day is not None:
            done(one, now)
            lift(db, one, "pause_id", None)


def lift(db: Any, offer: StaffOffer, field: str, actor: UUID | None) -> None:
    """End the hold this feed placed, the stop's or the suspension's."""
    hold_id = getattr(offer, field)
    if hold_id is not None:
        access_holds.lift(
            db, tenant_id=offer.tenant_id, hold_id=hold_id, actor_party_id=actor
        )
        setattr(offer, field, None)


def close(
    db: Any, offer: StaffOffer, actor: Party | SystemClose, now: datetime
) -> bool:
    """Close the linked user by the one leaver road; ``False`` where it was
    refused, such as for the last Super administrator."""
    tenant_id, user = offer.tenant_id, offer.user_party_id
    tenant = db.get(Tenant, tenant_id)
    assert user is not None
    roles = ",".join(sorted(people.role_slugs(db, tenant_id, user)))[:2000]
    try:
        with conflict_savepoint(db):
            was_super = close_leaver(
                db,
                tenant,
                actor,
                party_id=user,
                deactivate=_signs_in(db, tenant_id, user),
            )
    except ConflictError:
        return False
    if was_super:
        tell(db, tenant_id, SUPER_LEFT, offer, key_of(offer))
    elif roles:
        # what an earlier closing took is never forgotten for nothing
        both = {*(offer.ended_roles or "").split(","), *roles.split(",")}
        offer.ended_roles = ",".join(sorted(both - {""}))[:2000]
    settle(db, offer, now)
    return True


def _hold(
    db: Any, offer: StaffOffer, reason: str, *, source_suspension: bool = False
) -> UUID | None:
    try:
        with conflict_savepoint(db):
            return access_holds.place(
                db,
                tenant_id=offer.tenant_id,
                party_id=offer.user_party_id,
                read_only=False,
                reason=reason,
                actor_party_id=None,
                source_suspension=source_suspension,
            ).id
    except access_holds.HoldRefused:
        return None


def _withdraw(
    db: Any, offers: list[StaffOffer], live: list[StaffOffer], today: date
) -> bool:
    """What a record saying they are still there takes back; whether one does.
    This gives back and never closes, so it also runs while closing is off."""
    if not any(still_here(o, today) for o in live):
        return False
    for offer in offers:
        if offer.held_at is not None:
            came_back = offer.hold_id is not None
            lift(db, offer, "hold_id", None)
            offer.held_at = None
            if came_back:
                tell(db, offer.tenant_id, LIFTED, offer, today)
        if offer.acted_for and offer in live and still_here(offer, today):
            offer.acted_for = None
    if not any(o.standing == "suspended" for o in live):
        for offer in offers:
            lift(db, offer, "pause_id", None)
    return True


def _ready(live: list[StaffOffer], today: date) -> StaffOffer | None:
    """The leaving of one user that is due, if any: the last employment to end."""
    if any(still_here(o, today) for o in live):
        return None
    found = [o for o in live if leaving(o, today) and o.acted_for != key_of(o)]
    return found[-1] if found else None


def _linked(
    db: Any, tenant_id: UUID, *, lock: bool = False
) -> dict[UUID, list[StaffOffer]]:
    query = (
        select(StaffOffer)
        .where(
            StaffOffer.tenant_id == tenant_id,
            StaffOffer.user_party_id.is_not(None),
        )
        .order_by(StaffOffer.last_day, StaffOffer.id)
    )
    linked: dict[UUID, list[StaffOffer]] = {}
    for offer in db.scalars(query.with_for_update() if lock else query):
        linked.setdefault(offer.user_party_id, []).append(offer)
    return linked


def due_now(db: Any, tenant_id: UUID, now: datetime) -> int:
    """How many users switching on would act on today. It only reads."""
    today, counted = today_of(db, tenant_id, now), in_use(db, tenant_id)
    return sum(
        1
        for offers in _linked(db, tenant_id).values()
        if not any(o.held_at for o in offers)
        and _ready([o for o in offers if o.installation_id in counted], today)
    )


def run(db: Any, tenant_id: UUID, now: datetime) -> dict[str, int]:
    counts = {"closed": 0, "held": 0, "refused": 0, "named": 0}
    today = today_of(db, tenant_id, now)
    linked = _linked(db, tenant_id, lock=True)
    if not linked:
        return counts
    counted = in_use(db, tenant_id)
    on = automatic(db, tenant_id)
    due: list[StaffOffer] = []
    suspended: list[StaffOffer] = []
    paused = 0  # everybody suspended over there, those already held too
    for offers in linked.values():
        live = [o for o in offers if o.installation_id in counted]
        paused += any(o.standing == "suspended" and still_here(o, today) for o in live)
        if _withdraw(db, offers, live, today):
            suspended += [
                o for o in live if o.standing == "suspended" and o.pause_id is None
            ]
        elif not any(o.held_at is not None for o in offers):
            ready = _ready(live, today)
            if ready is not None:
                due.append(ready)
    if not on:
        db.flush()
        return counts

    supers = [o for o in due if has_super_role(db, tenant_id, o.user_party_id)]
    others = [o for o in due if o not in supers]
    since = now - timedelta(hours=int(resolve(db, WINDOW, tenant_id=tenant_id)))
    limit = int(resolve(db, STOP, tenant_id=tenant_id))
    # somebody with a hold: a Super administrator only named stops nobody else
    waiting = any(o.hold_id is not None for found in linked.values() for o in found)
    # people, not records
    lately = [
        user
        for user, offers in linked.items()
        if any(
            (o.acted_at is not None and o.acted_at >= since)
            or (o.held_at is not None and o.held_at >= since)
            for o in offers
        )
    ]
    # a Super administrator's closing is not counted towards holding others,
    # and is counted when another one would be closed
    recent = sum(1 for user in lately if not has_super_role(db, tenant_id, user))
    # once somebody is held, the stop lasts until a person has looked
    stop = bool(others) and (waiting or recent + len(others) > limit)
    spared = waiting or stop or len(lately) + len(due) > limit
    # however long they have been suspended: no age takes anybody out of it
    many = paused > limit
    every = max(1, int(resolve(db, REMIND, tenant_id=tenant_id)))
    reminder = today.toordinal() // every
    for offer in suspended:
        if (spared or many) and has_super_role(db, tenant_id, offer.user_party_id):
            counts["named"] += 1
            tell(db, tenant_id, SUPER_NAMED, offer, reminder)
            continue
        offer.pause_id = _hold(db, offer, _PAUSE_REASON, source_suspension=True)
        if offer.pause_id is None:
            tell(db, tenant_id, NOT_SUSPENDED, offer, today)
    for offer in others if stop else ():
        offer.hold_id = _hold(db, offer, _HELD_REASON)
        if offer.hold_id is None:
            counts["refused"] += 1
            tell(db, tenant_id, NOT_CLOSED, offer, today)
            continue
        offer.held_at = now
        counts["held"] += 1
        tell(db, tenant_id, HELD, offer, key_of(offer))
    for offer in supers if spared else ():
        offer.held_at = now  # waits for a person, with the sign-in untouched
        counts["named"] += 1
    # everybody waiting is named again, daily unless set otherwise, until answered
    for offers in linked.values():
        for offer in offers:
            if offer.held_at is not None:
                notice = HELD if offer.hold_id is not None else SUPER_NAMED
                tell(db, tenant_id, notice, offer, reminder)
    for offer in [*([] if spared else supers), *([] if stop else others)]:
        if close(db, offer, _word_of(db, offer), now):
            counts["closed"] += 1
        else:
            counts["refused"] += 1
            tell(db, tenant_id, NOT_CLOSED, offer, today)
    db.flush()
    return counts


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters=run(db, scope.tenant_id, datetime.now(UTC)))
