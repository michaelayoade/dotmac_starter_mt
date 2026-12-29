"""What a person does with what the other application says: say which user it
is, take a wrong closing back, answer for somebody held, and switch the
automatic closing."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import sessions
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, Worked
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import (
    AccessHold,
    ExternalIdentityBinding,
    Party,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.record_kind import action
from dotmac_kernel.role_rights import (
    GIVE_ROLES,
    STAFF_ROLE,
    give_staff,
    has_super_role,
    is_super_administrator,
)
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.waiting import FREE, MyTeam, WorkItem, WorkRows
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, or_, select

from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.access.service import grant_role, reactivate_user
from dotmac_staff_workspace.staff_feed import closing
from dotmac_staff_workspace.staff_feed.records import (
    MANAGE,
    StaffClosing,
    StaffOffer,
)


def _words(name: str, said: str) -> LocalizedText:
    return T(f"access_admin.staff_offer.{name}", said)


_GONE: Final = _words("gone", "Already dealt with")
_USER: Final = _words("user", "Choose a user who isn't linked yet")
_NOT_YOURS: Final = _words("not_yours", "You can't act on that user's sign-in")
_REASON: Final = _words("reason", "Say why")
_NOT_CLOSED: Final = _words(
    "not_closed",
    "It couldn't be closed: the last Super administrator is never closed",
)
_SUPER: Final = _words("super", "Only a Super administrator switches this")
_BACK: Final = _words("back", "The other application says they are still there")
_SUPERS: Final = _words(
    "supers", "Only a Super administrator answers for a Super administrator"
)
_ANSWER_FIRST: Final = _words(
    "answer_first",
    "Answer the closing first: Not a leaver, then give the former roles back",
)


def _signs_in_here(tenant_id: UUID) -> Any:
    """Whoever has a password here or signs in through the outside provider."""
    return or_(
        *(
            Party.id.in_(select(model.party_id).where(model.tenant_id == tenant_id))
            for model in (UserCredential, ExternalIdentityBinding)
        )
    )


def _offer(ctx: ListContext, record_id: Any) -> StaffOffer:
    offer = ctx.db.get(StaffOffer, record_id, with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return offer


def _who(ctx: ListContext) -> tuple[Tenant, Party]:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    actor = ctx.db.get(Party, UUID(ctx.actor_id))
    if tenant is None or actor is None:
        raise ActionRefused(_NOT_YOURS)
    return tenant, actor


def _may(ctx: ListContext, user: UUID) -> tuple[Tenant, Party]:
    """Linking and unlinking are closing: the right to act on that user."""
    tenant, actor = _who(ctx)
    try:
        people.may_act_on(ctx.db, tenant, actor, user)
    except ConflictError:
        raise ActionRefused(_NOT_YOURS) from None
    return tenant, actor


def _recorded(ctx: ListContext, offer: StaffOffer, what: str, **details: Any) -> None:
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=UUID(ctx.actor_id),
        actor_type="user",
        actor_id=ctx.actor_id,
        action=f"access_admin.staff_offer.{what}",
        entity_type="party",
        entity_id=str(offer.user_party_id),
        details={
            "connection_id": str(offer.installation_id),
            "their_id": offer.other_id,
            "last_day": offer.last_day.isoformat() if offer.last_day else None,
            **details,
        },
    )


def _free_users(ctx: ListContext) -> Sequence[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Party.is_active.is_(True),
            _signs_in_here(ctx.tenant_id),
        )
        .order_by(Party.display_name)
    )
    return [(str(party), name) for party, name in rows]


def _chosen(values: Mapping[str, Any]) -> UUID:
    try:
        return UUID(str(values.get("user") or ""))
    except ValueError:
        raise ActionRefused(_USER) from None


def _ends(db: Any, tenant_id: UUID, user: UUID) -> list[str]:
    """What the closing would end for this user, in words."""
    roles = sorted(people.role_slugs(db, tenant_id, user))
    keys = db.scalar(
        select(func.count())
        .select_from(MachineCredential)
        .where(
            MachineCredential.tenant_id == tenant_id,
            MachineCredential.made_by_party_id == user,
            MachineCredential.revoked_at.is_(None),
            MachineCredential.source_application.is_distinct_from(
                people.CONNECTION_KEY_APPLICATION
            ),
        )
    )
    # a key never comes back
    made = [f"API keys they made, for good: {keys}"] if keys else []
    if has_super_role(db, tenant_id, user):
        return [
            "Sign-in and open sessions",
            *made,
            "Roles stay until another Super administrator takes them away",
            "The last Super administrator is never closed",
        ]
    return ["Sign-in and open sessions", *made, *(f"Role: {r}" for r in roles)]


def _link_works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    """Shown before the press; it only reads, so it takes no lock."""
    offer = ctx.db.get(StaffOffer, UUID(str(record_id)))
    if offer is None or offer.tenant_id != ctx.tenant_id or offer.user_party_id:
        raise ActionRefused(_GONE)
    ends = _ends(ctx.db, ctx.tenant_id, _chosen(values))
    return Worked(columns=("Closing will end",), rows=tuple((e,) for e in ends))


def link(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id)
    user = _chosen(values)
    if offer.user_party_id is not None:
        raise ActionRefused(_GONE)
    taken = ctx.db.scalar(
        select(StaffOffer.id)
        .where(
            StaffOffer.tenant_id == ctx.tenant_id,
            StaffOffer.installation_id == offer.installation_id,
            StaffOffer.user_party_id == user,
        )
        .limit(1)
    )
    if taken is not None:
        raise ActionRefused(_USER)
    _may(ctx, user)
    confirm_worked()
    offer.user_party_id, offer.linked_by = user, UUID(ctx.actor_id)
    offer.acted_for = offer.acted_at = offer.held_at = None
    _recorded(ctx, offer, "link")


def unlink(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id)
    reason = str(values.get("why") or "").strip()
    if offer.user_party_id is None:
        raise ActionRefused(_GONE)
    if not reason:
        raise ActionRefused(_REASON)
    _may(ctx, offer.user_party_id)
    user = ctx.db.get(Party, offer.user_party_id)
    shut = user is not None and not user.is_active
    if offer.held_at or offer.ended_roles or (offer.acted_for and shut):
        raise ActionRefused(_ANSWER_FIRST)
    closing.lift(ctx.db, offer, "hold_id", UUID(ctx.actor_id))
    closing.lift(ctx.db, offer, "pause_id", UUID(ctx.actor_id))
    _recorded(ctx, offer, "unlink", reason=reason[:240])
    offer.user_party_id = offer.linked_by = None
    offer.acted_for = offer.acted_at = offer.held_at = None
    offer.ended_roles = None


def _keep(ctx: ListContext, offer: StaffOffer, reason: str) -> None:
    """Not a leaver: what was held or closed comes back, and this leaving never
    acts again. Roles are offered apart; keys stay ended."""
    assert offer.user_party_id is not None
    tenant, actor = _may(ctx, offer.user_party_id)
    closing.lift(ctx.db, offer, "hold_id", actor.id)
    user = ctx.db.get(Party, offer.user_party_id)
    if offer.held_at is None and user is not None and not user.is_active:
        reactivate_user(ctx.db, tenant, actor, party_id=user.id)
    closing.settle(ctx.db, offer, datetime.now(UTC))
    _recorded(ctx, offer, "not_a_leaver", reason=reason[:240])


def not_a_leaver(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id)
    reason = str(values.get("why") or "").strip()
    if offer.user_party_id is None or (offer.held_at is None and not offer.acted_for):
        raise ActionRefused(_GONE)
    if not reason:
        raise ActionRefused(_REASON)
    _keep(ctx, offer, reason)


def _stands(ctx: ListContext, offer: StaffOffer, *, lock: bool = True) -> bool:
    """Looked at again before closing: no record says they are still there."""
    today = closing.today_of(ctx.db, ctx.tenant_id, datetime.now(UTC))
    counted = closing.in_use(ctx.db, ctx.tenant_id)
    return not any(
        closing.still_here(one, today)
        for one in closing.offers_of(
            ctx.db, ctx.tenant_id, offer.user_party_id, lock=lock
        )
        if one.installation_id in counted
    )


def _close_one(ctx: ListContext, offer: StaffOffer) -> None:
    assert offer.user_party_id is not None
    _, actor = _may(ctx, offer.user_party_id)
    if not _stands(ctx, offer):
        raise ActionRefused(_BACK)
    closing.lift(ctx.db, offer, "hold_id", actor.id)
    if not closing.close(ctx.db, offer, actor, datetime.now(UTC)):
        raise ActionRefused(_NOT_CLOSED)


def close_held(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    offer = _offer(ctx, record_id)
    if offer.held_at is None:
        raise ActionRefused(_GONE)
    _close_one(ctx, offer)


def _all_held(ctx: ListContext, *, lock: bool = True) -> list[StaffOffer]:
    query = (
        select(StaffOffer)
        .where(
            StaffOffer.tenant_id == ctx.tenant_id,
            StaffOffer.held_at.is_not(None),
        )
        # the job's order, so the two never wait for each other
        .order_by(StaffOffer.last_day, StaffOffer.id)
    )
    return list(ctx.db.scalars(query.with_for_update() if lock else query))


def _answerable(ctx: ListContext) -> list[StaffOffer]:
    """A Super administrator's waits for a Super administrator."""
    mine = is_super_administrator(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    return [
        o
        for o in _all_held(ctx)
        if mine or not has_super_role(ctx.db, ctx.tenant_id, o.user_party_id)
    ]


def _passed_over(
    ctx: ListContext, offer: StaffOffer, *, lock: bool = True
) -> LocalizedText | None:
    """Why this press can't close this one, or nothing. It only reads."""
    assert offer.user_party_id is not None
    if has_super_role(ctx.db, ctx.tenant_id, offer.user_party_id) and not (
        is_super_administrator(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    ):
        return _SUPERS
    try:
        _may(ctx, offer.user_party_id)
    except ActionRefused:
        return _NOT_YOURS
    return None if _stands(ctx, offer, lock=lock) else _BACK


def close_all_held(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """Whoever can't be closed stays held and is passed over; the others close.
    The names and reasons are shown before the press and recorded."""
    held = _all_held(ctx)
    confirm_worked()
    for offer in held:
        if offer.held_at is None:
            continue  # settled with an earlier record of the same person
        why = _passed_over(ctx, offer)
        if why is None:
            try:
                # a refusal takes back only what was done for this one
                with conflict_savepoint(ctx.db):
                    _close_one(ctx, offer)
                continue
            except ActionRefused as refused:
                why = refused.word or _NOT_CLOSED
        _recorded(ctx, offer, "passed_over", why=why.default)


def _close_all_works(
    ctx: ListContext, record_id: Any, values: Mapping[str, Any]
) -> Worked:
    rows = []
    for offer in _all_held(ctx, lock=False):
        why = _passed_over(ctx, offer, lock=False)
        said = "Access ends" if why is None else f"Passed over: {why.default}"
        rows.append((offer.name, said))
    return Worked(columns=("Held", "What happens"), rows=tuple(rows))


def keep_all_held(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    reason = str(values.get("why") or "").strip()
    if not reason:
        raise ActionRefused(_REASON)
    for offer in _answerable(ctx):
        _keep(ctx, offer, reason)


def give_back(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """The roles the closing took, given by the person who confirms, under the
    ordinary rules of giving roles."""
    offer = _offer(ctx, record_id)
    if offer.user_party_id is None or not offer.ended_roles:
        raise ActionRefused(_GONE)
    tenant, actor = _may(ctx, offer.user_party_id)
    for slug in offer.ended_roles.split(","):
        if slug == STAFF_ROLE:
            give_staff(
                ctx.db,
                tenant_id=ctx.tenant_id,
                party_id=offer.user_party_id,
                road="given_back",
                actor_party_id=actor.id,
            )
            continue
        role_id = ctx.db.scalar(
            select(Role.id).where(
                Role.tenant_id == ctx.tenant_id,
                Role.slug == slug,
                Role.retired_at.is_(None),
            )
        )
        if role_id is not None:
            grant_role(
                ctx.db, tenant, actor, party_id=offer.user_party_id, role_id=role_id
            )
    offer.ended_roles = None


def _require_super(ctx: ListContext) -> None:
    if not is_super_administrator(ctx.db, ctx.tenant_id, UUID(ctx.actor_id)):
        raise ActionRefused(_SUPER)


def _switch(ctx: ListContext, row: StaffClosing, on: bool) -> None:
    row.automatic, row.changed_by = on, UUID(ctx.actor_id)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=UUID(ctx.actor_id),
        actor_type="user",
        actor_id=ctx.actor_id,
        action="access_admin.staff_closing.switch",
        entity_type="staff_closing",
        entity_id=str(row.id),
        details={"automatic": on},
    )


def make_switch(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> UUID:
    """The row starts off: switching on is its own press, which says how many
    are due."""
    _require_super(ctx)
    if ctx.db.scalar(
        select(StaffClosing.id).where(StaffClosing.tenant_id == ctx.tenant_id)
    ):
        raise ActionRefused(_GONE)
    row = StaffClosing(
        id=record_id or uuid4(),
        tenant_id=ctx.tenant_id,
        name=str(values.get("name") or "Automatic closing")[:80],
    )
    ctx.db.add(row)
    _switch(ctx, row, False)
    ctx.db.flush()
    return row.id


def _turn(on: bool) -> Any:
    def turn(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
        _require_super(ctx)
        row = ctx.db.get(StaffClosing, record_id, with_for_update=True)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(_GONE)
        if on:
            confirm_worked()
        _switch(ctx, row, on)

    return turn


def _on_works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    due = closing.due_now(ctx.db, ctx.tenant_id, datetime.now(UTC))
    return Worked(columns=("Leavers due today",), rows=((str(due),),))


def _closes(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What closing would end for the linked user."""
    found = db.execute(
        select(StaffOffer.id, StaffOffer.user_party_id, Party.display_name)
        .join(Party, Party.id == StaffOffer.user_party_id)
        .where(StaffOffer.tenant_id == scope.tenant_id, StaffOffer.id.in_(list(ids)))
    ).all()
    return {
        offer_id: f"{name}: " + "; ".join(_ends(db, scope.tenant_id, user))
        for offer_id, user, name in found
    }


CLOSES: Final = computed(
    "closes", "Linked user; closing ends", _closes, label_id="staff_offer.closes"
)


def _waits_since(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, datetime]:
    """Since when each one waits: held for a person, or held because suspended
    there. A Super administrator only named has no hold, so it is when the other
    application last changed their record."""
    found = db.execute(
        select(
            StaffOffer.id,
            StaffOffer.user_party_id,
            StaffOffer.held_at,
            StaffOffer.pause_id,
            StaffOffer.standing,
            StaffOffer.updated_at,
        ).where(
            StaffOffer.tenant_id == scope.tenant_id,
            StaffOffer.id.in_(list(ids)),
            StaffOffer.user_party_id.is_not(None),
        )
    ).all()
    paused = {one.pause_id for one in found if one.pause_id is not None}
    began = dict(
        db.execute(
            select(AccessHold.id, AccessHold.starts_at).where(
                AccessHold.tenant_id == scope.tenant_id,
                AccessHold.id.in_(paused),
                AccessHold.lifted_at.is_(None),
            )
        ).all()
    )
    on = closing.automatic(db, scope.tenant_id)
    since = {}
    for one in found:
        if one.held_at is not None:
            since[one.id] = one.held_at
        elif one.pause_id in began:
            since[one.id] = began[one.pause_id]
        elif (
            on
            and one.pause_id is None
            and one.standing == "suspended"
            and has_super_role(db, scope.tenant_id, one.user_party_id)
        ):
            since[one.id] = one.updated_at
    return since


SINCE: Final = computed(
    "waits_since",
    "Waits since",
    _waits_since,
    type=ColumnType.DATETIME,
    label_id="staff_offer.waits_since",
)

_WHY: Final = ActionField("why", _words("why", "Why"), "text", required=True)

ACTIONS: Final = (
    action(
        "link",
        _words("link", "It is this user"),
        MANAGE,
        link,
        ask=(
            ActionField("user", _words("which", "User"), "select", True, _free_users),
        ),
        confirm=_words(
            "link_confirm",
            "Once their last day there is over, and automatic closing is on, "
            "this user's sign-in and roles end.",
        ),
        refusals=(_GONE, _USER, _NOT_YOURS),
        works_out=_link_works,
    ),
    action(
        "unlink",
        _words("unlink", "Undo the link"),
        MANAGE,
        unlink,
        ask=(_WHY,),
        refusals=(_GONE, _REASON, _NOT_YOURS, _ANSWER_FIRST),
        confirm_self=True,
    ),
    action(
        "not_a_leaver",
        _words("not_a_leaver", "Not a leaver"),
        MANAGE,
        not_a_leaver,
        ask=(_WHY,),
        refusals=(_GONE, _REASON, _NOT_YOURS),
        confirm_self=True,
    ),
    action(
        "give_back",
        _words("give_back", "Give the former roles back"),
        GIVE_ROLES,
        give_back,
        confirm=_words("give_back_confirm", "Give the roles the closing took?"),
        refusals=(_GONE, _NOT_YOURS),
        confirm_self=True,
    ),
    action(
        "close_held",
        _words("close_held", "Close this one"),
        MANAGE,
        close_held,
        confirm=_words("close_held_confirm", "End this user's access?"),
        refusals=(_GONE, _NOT_YOURS, _NOT_CLOSED, _BACK),
    ),
    action(
        "close_all_held",
        _words("close_all_held", "Close all held"),
        MANAGE,
        close_all_held,
        confirm=_words(
            "close_all_confirm",
            "End the access of everybody held? Whoever can't be closed stays held.",
        ),
        works_out=_close_all_works,
    ),
    action(
        "keep_all_held",
        _words("keep_all_held", "Keep all held"),
        MANAGE,
        keep_all_held,
        ask=(_WHY,),
        refusals=(_REASON, _NOT_YOURS),
        confirm_self=True,
    ),
)

SWITCH_ACTIONS: Final = (
    action(
        "turn_on",
        _words("on", "Switch on"),
        MANAGE,
        _turn(True),
        confirm=_words("on_confirm", "Close access by itself when somebody leaves?"),
        refusals=(_SUPER, _GONE),
        works_out=_on_works,
    ),
    action(
        "turn_off",
        _words("off", "Switch off"),
        MANAGE,
        _turn(False),
        confirm=_words("off_confirm", "Stop closing access by itself?"),
        refusals=(_SUPER, _GONE),
    ),
)


def linked_to_nobody(db: Any, tenant_id: UUID) -> list[Any]:
    """Users who sign in as staff and whom no offer is linked to, as (id, name,
    created). A link on a replaced or switched-off connection is one to make
    again. The work list and the staff differences both read this."""
    linked = select(StaffOffer.user_party_id).where(
        StaffOffer.tenant_id == tenant_id,
        StaffOffer.user_party_id.is_not(None),
        StaffOffer.installation_id.in_(closing.in_use(db, tenant_id)),
    )
    return list(
        db.execute(
            select(Party.id, Party.display_name, Party.created_at).where(
                Party.tenant_id == tenant_id,
                Party.is_active.is_(True),
                Party.id.not_in(linked),
                _signs_in_here(tenant_id),
            )
        )
    )


def _unlinked(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """Once another application has said who its staff are: the users nobody
    there is linked to, such as contractors. Also while closing is off, so the
    switch can be judged beforehand."""
    if view != FREE or not ctx.db.scalar(
        select(StaffOffer.id).where(StaffOffer.tenant_id == ctx.tenant_id).limit(1)
    ):
        return []
    rows = linked_to_nobody(ctx.db, ctx.tenant_id)
    return [
        WorkItem(
            source=_UNLINKED,
            record_id=str(party),
            title=f"{name} is not linked to a staff record elsewhere",
            kind=T("access_admin.work.unlinked_user", "User without a link"),
            held=FREE,
            href="/admin/access/users",
            since=sessions.aware(made),
        )
        for party, name, made in rows
    ]


_UNLINKED: Final = "access_admin.users_without_a_link"
UNLINKED: Final = WorkRows(_UNLINKED, rows=_unlinked, right=MANAGE)
