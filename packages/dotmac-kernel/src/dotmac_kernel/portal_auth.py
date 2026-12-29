"""Signing in to a portal (customer, reseller, installer), apart from staff.

Own access rows, passwords, sessions, links, cookie and pages. A portal person
is a ``SignedInPerson`` of one audience who holds that portal's admission right
and the rights data is ``ShownTo`` that audience under, and never a role: a
person who is also an employee gets nothing of staff here. A right that any
staff role carries, or a sensitive one, is left out.

Nothing here commits.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy import ColumnElement, exists, or_, select, update
from sqlalchemy.orm import Session

from dotmac_kernel import (
    account_notices,
    address_confirmation,
    portal_second_factor,
    sessions,
)
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.doctype_resource import audience_rights
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.models import (
    AccessHold,
    ExternalIdentityBinding,
    Party,
    PartyType,
    PortalAccess,
    PortalLink,
    PortalSecondFactor,
    PortalSession,
    Tenant,
    UserCredential,
)
from dotmac_kernel.one_time_links import INVITATION_HOURS, RESET_MINUTES
from dotmac_kernel.outside_switches import closed_rights
from dotmac_kernel.security import hash_password, hash_token, verify_password
from dotmac_kernel.settings_resolver import SettingSpec, resolve
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import AUDIENCES, CUSTOMER, STAFF

logger = logging.getLogger(__name__)

#: The surface code a portal's sign-in is composed under.
PORTAL_SIGNIN_SURFACE = "portal_signin"
PORTAL_AUDIENCES = tuple(a for a in AUDIENCES if a != STAFF)
_DUMMY_HASH = hash_password("portal-dummy-password-for-constant-work")


def cookie_name(audience: str) -> str:
    return f"portal_{audience}_session"


def admission_right(audience: str) -> str:
    return f"portal_{audience}.access"


#: ``(module, audience)``: rights held only while a company's setting is on.
_SWITCHED: dict[tuple[str, str], SettingSpec[bool]] = {}
#: ``(db, tenant_id, party_id)``: does anybody still let this person in?
LetsIn = Callable[[Session, UUID, UUID], bool]
_LETS_IN: dict[str, LetsIn] = {}


def shown_only_when(module: str, audience: str, spec: SettingSpec[bool]) -> None:
    """What ``module`` shows ``audience`` is theirs only where the company
    switched ``spec`` on."""
    _SWITCHED[(module, audience)] = spec


def let_in_by(audience: str, ask: LetsIn | None) -> None:
    """The application's one question, asked on every request and by every
    road that signs in: without a yes the access does not work."""
    if ask is None:
        _LETS_IN.pop(audience, None)
    else:
        _LETS_IN[audience] = ask


#: ``(db, tenant_id, party_id)``: the numbers this person knows as theirs.
Numbers = Callable[[Session, UUID, UUID], list[str]]
_NUMBERS: dict[str, Numbers] = {}


def numbered_by(audience: str, ask: Numbers) -> None:
    """The module whose records open ``audience``'s portal says their numbers."""
    _NUMBERS[audience] = ask


def numbers_of(
    db: Session, tenant_id: UUID, audience: str, party_id: UUID
) -> list[str]:
    ask = _NUMBERS.get(audience)
    return [] if ask is None else ask(db, tenant_id, party_id)


def rights_of(
    audience: str, db: Session | None = None, tenant_id: UUID | None = None
) -> frozenset[str]:
    """The portal's admission right and what the loaded definitions give the
    audience. No staff role carries any of them. A switched right is held back
    where the company has not switched it on, or nobody can ask."""
    found = frozenset({admission_right(audience)}) | audience_rights(audience)
    off: set[str] = set()
    for (module, who), spec in _SWITCHED.items():
        held = {r for r in found if r.split(".")[0::2][:2] == [module, who]}
        if who == audience and held:
            if db is None or resolve(db, spec, tenant_id=tenant_id) is not True:
                off |= held
    return found - off


def open_rights(db: Session, tenant_id: UUID, audience: str) -> frozenset[str]:
    """``rights_of`` less what the organisation has switched off."""
    found = rights_of(audience, db, tenant_id)
    if audience != CUSTOMER:
        return found
    return found - closed_rights(db, tenant_id)


# ── Access ──────────────────────────────────────────────────────────────────


def _person_works() -> ColumnElement[bool]:
    """A person who left the staff is switched off for staff and stays a
    customer: their portal is closed by withdrawing the access. Without a staff
    sign-in (a password, or a link to the outside provider still active),
    switching the person off closes the portal too."""
    return or_(
        Party.is_active.is_(True),
        exists().where(
            UserCredential.tenant_id == Party.tenant_id,
            UserCredential.party_id == Party.id,
        ),
        exists().where(
            ExternalIdentityBinding.tenant_id == Party.tenant_id,
            ExternalIdentityBinding.party_id == Party.id,
            ExternalIdentityBinding.is_active.is_(True),
        ),
    )


def person_works() -> ColumnElement[bool]:
    """The portal's own rule of who is still a customer, for a query on
    ``Party``: also what a message to a customer asks."""
    return _person_works()


def _access(
    db: Session, tenant_id: UUID, audience: str, *where: Any
) -> tuple[PortalAccess, Party] | None:
    row = db.execute(
        select(PortalAccess, Party)
        .join(
            Party,
            (Party.tenant_id == PortalAccess.tenant_id)
            & (Party.id == PortalAccess.party_id),
        )
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.is_active.is_(True),
            Party.party_type == PartyType.person,
            _person_works(),
            *where,
        )
    ).first()
    if row is None:
        return None
    ask = _LETS_IN.get(audience)
    if ask is not None and not ask(db, tenant_id, row[1].id):
        return None
    return row[0], row[1]


def access_for(
    db: Session, *, tenant_id: UUID, audience: str, email: str
) -> tuple[PortalAccess, Party] | None:
    """The working access behind an address, or None."""
    address = normalize_email(email)
    if not address or len(address) > 320 or "\x00" in address:
        return None
    return _access(db, tenant_id, audience, PortalAccess.email == address)


def check_password(
    db: Session, *, tenant_id: UUID, audience: str, email: str, password: str
) -> PortalAccess | None:
    """One verification whether or not the account exists."""
    found = access_for(db, tenant_id=tenant_id, audience=audience, email=email)
    stored = found[0].password_hash if found else None
    right = verify_password(password[:1024], stored or _DUMMY_HASH)
    return found[0] if found and stored and right else None


def access_of_party(
    db: Session, *, tenant_id: UUID, audience: str, party_id: UUID
) -> PortalAccess | None:
    found = _access(db, tenant_id, audience, PortalAccess.party_id == party_id)
    return found[0] if found else None


class OtherAddress(ValueError):
    """This person already signs in on this portal with another address."""


def give_access(
    db: Session,
    *,
    tenant_id: UUID,
    audience: str,
    party_id: UUID,
    email: str,
    move: bool = False,
) -> PortalAccess:
    """A new sign-in, or an ended one given back. An existing sign-in's address
    changes only where ``move`` says so (the change of address itself, which
    asks the person's own code): the old address is told."""
    if audience not in PORTAL_AUDIENCES:
        raise ValueError(f"a portal is for one of {PORTAL_AUDIENCES}")
    address = normalize_email(email)
    row = db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.party_id == party_id,
        )
    ).first()
    if row is None:
        row = PortalAccess(
            tenant_id=tenant_id,
            party_id=party_id,
            audience=audience,
            email=address,
        )
        db.add(row)
    elif row.email != address and not move:
        raise OtherAddress("this person signs in with another address")
    elif not row.is_active or row.email != address:
        # Given back, or moved to another address: the old password and the old
        # sessions do not come with it.
        old = row.email
        row.is_active, row.password_hash, row.email = True, None, address
        end_sessions(db, row)
        _end_links(db, row)
        if old != address:
            account_notices.address_gone(
                db,
                tenant_id=tenant_id,
                party_id=party_id,
                channel="email",
                old=old,
                signs_in=True,
            )
            db.flush()
            account_notices.tell(db, tenant_id, party_id, "address")
    db.flush()
    return row


def end_sessions(
    db: Session,
    access: PortalAccess,
    *,
    session_id: UUID | None = None,
    keep: UUID | None = None,
) -> None:
    where = [
        PortalSession.tenant_id == access.tenant_id,
        PortalSession.access_id == access.id,
        PortalSession.revoked_at.is_(None),
    ]
    if session_id is not None:
        where.append(PortalSession.id == session_id)
    if keep is not None:
        where.append(PortalSession.id != keep)
    db.execute(
        update(PortalSession)
        .where(*where)
        .values(revoked_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    # everywhere, not just "my other devices": a link already sent ends too
    if session_id is None and keep is None:
        _end_links(db, access)


def withdraw_access(db: Session, access: PortalAccess) -> None:
    """At once on every road: the access, its sessions and its links."""
    access.is_active = False
    db.flush()
    end_sessions(db, access)
    _end_links(db, access)


def access_lacked(
    db: Session, *, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> list[str]:
    """The portals the merged person can sign in to and the kept one can't. A
    merge is refused while there are any: it gives nobody access."""
    rows = db.execute(
        select(PortalAccess.party_id, PortalAccess.audience).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.party_id.in_((keep_id, drop_id)),
            PortalAccess.is_active.is_(True),
        )
    ).all()
    kept = {audience for party_id, audience in rows if party_id == keep_id}
    return sorted(a for p, a in rows if p == drop_id and a not in kept)


def merge_access(
    db: Session, *, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> dict[str, list[str]]:
    """Two records turn out to be one person. The owner of the merge calls this
    in its transaction, and refuses the merge while `access_lacked` names a
    portal.

    Nobody gains access. A working sign-in never moves: where the kept person
    has one for the portal, the other is withdrawn; where not, it stays where it
    is. A withdrawn one the kept person has none for goes over, withdrawn. Every
    session and open link of the merged person ends, and their holds restrict
    the kept one. Returns the ids of what was changed."""
    if keep_id == drop_id:
        raise ValueError("name two different people")
    held = {
        row.audience: row
        for row in db.scalars(
            select(PortalAccess)
            .where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.party_id.in_((keep_id, drop_id)),
            )
            .order_by(PortalAccess.id)
            .with_for_update()
        )
        if row.party_id == keep_id
    }
    dropped = db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id, PortalAccess.party_id == drop_id
        )
    ).all()
    moved: list[str] = []
    withdrawn: list[str] = []
    for row in dropped:
        end_sessions(db, row)
        _end_links(db, row)
        if row.audience in held:
            if row.is_active:
                withdrawn.append(str(row.id))
            row.is_active = False
            continue
        if row.is_active:
            continue
        for model in (PortalSession, PortalSecondFactor, PortalLink):
            db.execute(
                update(model)
                .where(model.tenant_id == tenant_id, model.access_id == row.id)
                .values(party_id=keep_id)
                .execution_options(synchronize_session=False)
            )
        row.party_id = keep_id
        moved.append(str(row.id))
    restricted = [
        str(one)
        for one in db.scalars(
            select(AccessHold.id).where(
                AccessHold.tenant_id == tenant_id, AccessHold.party_id == drop_id
            )
        )
    ]
    db.execute(
        update(AccessHold)
        .where(AccessHold.tenant_id == tenant_id, AccessHold.party_id == drop_id)
        .values(party_id=keep_id)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    changed = {
        "moved public.portal_accesses.party_id": moved,
        "withdrawn public.portal_accesses": withdrawn,
        "moved public.access_holds.party_id": restricted,
    }
    return {key: ids for key, ids in changed.items() if ids}


# ── Sessions ────────────────────────────────────────────────────────────────


def _idle(db: Session, tenant_id: UUID) -> timedelta:
    return timedelta(minutes=resolve(db, sessions.IDLE_MINUTES, tenant_id=tenant_id))


def new_session(
    db: Session,
    access: PortalAccess,
    *,
    user_agent: str | None = None,
    second_step_at: datetime | None = None,
) -> tuple[str, int]:
    """The token and the cookie's lifetime in seconds. The same idle time and
    longest session settings as staff, without their roles' limits."""
    now = datetime.now(UTC)
    life = sessions.longest(db, access.tenant_id)
    token = secrets.token_urlsafe(32)
    agent = "".join(ch for ch in (user_agent or "") if ch.isprintable())[:400]
    db.add(
        PortalSession(
            tenant_id=access.tenant_id,
            party_id=access.party_id,
            access_id=access.id,
            token_hash=hash_token(token),
            expires_at=now + life,
            idle_expires_at=now + min(_idle(db, access.tenant_id), life),
            last_seen_at=now,
            user_agent=agent or None,
            second_step_at=second_step_at,
        )
    )
    db.flush()
    return token, int(life.total_seconds())


def _working(tenant_id: UUID, now: datetime) -> tuple:
    return (
        PortalSession.tenant_id == tenant_id,
        PortalSession.revoked_at.is_(None),
        PortalSession.expires_at > now,
        PortalSession.idle_expires_at > now,
    )


def _find(db: Session, tenant_id: UUID, token: str) -> PortalSession | None:
    """The working session behind a token. One replaced by a renewal counts
    within the grace only; used after it, the session is ended."""
    now = datetime.now(UTC)
    digest = hash_token(token)
    session = db.scalars(
        select(PortalSession)
        .where(
            *_working(tenant_id, now),
            or_(
                PortalSession.token_hash == digest,
                PortalSession.previous_token_hash == digest,
            ),
        )
        .execution_options(populate_existing=True)
    ).first()
    if session is None or session.token_hash == digest:
        return session
    grace = timedelta(seconds=resolve(db, sessions.GRACE_SECONDS, tenant_id=tenant_id))
    rotated = session.token_rotated_at
    if rotated and sessions.aware(rotated) + grace > now:
        return session
    _end_reused(tenant_id, session.id)
    return None


def _end_reused(tenant_id: UUID, session_id: UUID) -> None:
    """In its own transaction: the refused request rolls its own one back."""
    from dotmac_kernel.session_runtime import resolve_database_runtime

    logger.warning("a replaced portal token was used again: the session is ended")
    with resolve_database_runtime().tenant_session(tenant_id) as db:
        db.execute(
            update(PortalSession)
            .where(PortalSession.tenant_id == tenant_id, PortalSession.id == session_id)
            .values(revoked_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )


def renew(db: Session, *, tenant_id: UUID, token: str) -> tuple[str, int] | None:
    """A new token for the same session, and the seconds it has left. The end of
    the session does not move."""
    session = _find(db, tenant_id, token)
    if session is None or session.token_hash != hash_token(token):
        return None
    now = datetime.now(UTC)
    new = secrets.token_urlsafe(32)
    ends = sessions.aware(session.expires_at)
    session.previous_token_hash = session.token_hash
    session.token_hash = hash_token(new)
    session.token_rotated_at = session.last_seen_at = now
    session.idle_expires_at = min(now + _idle(db, tenant_id), ends)
    db.flush()
    return new, max(int((ends - now).total_seconds()), 1)


def own_sessions(db: Session, access: PortalAccess) -> list[PortalSession]:
    return list(
        db.scalars(
            select(PortalSession)
            .where(
                *_working(access.tenant_id, datetime.now(UTC)),
                PortalSession.access_id == access.id,
            )
            .order_by(PortalSession.last_seen_at.desc())
        )
    )


def mark_second_step(db: Session, access: PortalAccess, session_id: UUID) -> None:
    db.execute(
        update(PortalSession)
        .where(
            PortalSession.tenant_id == access.tenant_id,
            PortalSession.access_id == access.id,
            PortalSession.id == session_id,
        )
        .values(second_step_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def sign_out(db: Session, *, tenant_id: UUID, token: str) -> None:
    now = datetime.now(UTC)
    digest = hash_token(token)
    db.execute(
        update(PortalSession)
        .where(
            *_working(tenant_id, now),
            or_(
                PortalSession.token_hash == digest,
                PortalSession.previous_token_hash == digest,
            ),
        )
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )


def person_of(
    db: Session, *, tenant_id: UUID, audience: str, token: str
) -> SignedInPerson | None:
    session = _find(db, tenant_id, token)
    if session is None:
        return None
    found = _access(db, tenant_id, audience, PortalAccess.id == session.access_id)
    if found is None:
        return None
    access, party = found
    # Who must use the second step now, and did not prove it, signs in again.
    if session.second_step_at is None and portal_second_factor.needed(db, access):
        return None
    now = datetime.now(UTC)
    if now - sessions.aware(session.last_seen_at) >= timedelta(minutes=1):
        session.last_seen_at = now
        session.idle_expires_at = min(
            now + _idle(db, tenant_id), sessions.aware(session.expires_at)
        )
    return SignedInPerson(
        id=party.id,
        tenant_id=tenant_id,
        display_name=party.display_name,
        email=access.email,
        audience=audience,
        permissions=open_rights(db, tenant_id, audience),
        second_factor_at=session.second_step_at,
        session_ref=str(session.id),
    )


class PortalSource:
    """The kernel's ``PersonSource`` for portal facets (``signed_in``)."""

    cookie_names = frozenset(cookie_name(a) for a in PORTAL_AUDIENCES)

    def identify(
        self,
        request: Request,
        *,
        tenant: Any,
        surface: str,
        audiences: frozenset[str],
    ) -> SignedInPerson | None:
        from dotmac_kernel.session_runtime import resolve_database_runtime

        # Browser pages only; a portal has no program interface.
        if surface != "web" or len(audiences) != 1:
            return None
        audience = next(iter(audiences))
        token = request.cookies.get(cookie_name(audience))
        if not token:
            return None
        with resolve_database_runtime().tenant_session(tenant.id) as db:
            return person_of(db, tenant_id=tenant.id, audience=audience, token=token)

    def sign_in_url(self, request: Request, *, audiences: frozenset[str]) -> str:
        registry = request.app.state.web_surface_registry
        facet = str(getattr(request.scope.get("route"), "name", "")).split(":")[1]
        return registry.login_path(request, facet)


# ── One-time links ──────────────────────────────────────────────────────────


def _stamp(access: PortalAccess) -> str:
    return hash_token(f"portal-stamp:{access.password_hash or ''}")


def _end_links(db: Session, access: PortalAccess) -> None:
    db.execute(
        update(PortalLink)
        .where(
            PortalLink.tenant_id == access.tenant_id,
            PortalLink.access_id == access.id,
            PortalLink.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def send_link(
    db: Session,
    access: PortalAccess,
    *,
    sign_in_url: str,
    invitation: bool,
) -> None:
    """A link that works once, by the messages road, in this transaction. A
    newer link ends the older."""
    _end_links(db, access)
    token = secrets.token_urlsafe(32)
    life = (
        timedelta(hours=resolve(db, INVITATION_HOURS, tenant_id=access.tenant_id))
        if invitation
        else timedelta(minutes=resolve(db, RESET_MINUTES, tenant_id=access.tenant_id))
    )
    db.add(
        PortalLink(
            tenant_id=access.tenant_id,
            party_id=access.party_id,
            access_id=access.id,
            token_hash=hash_token(token),
            stamp=_stamp(access),
            expires_at=datetime.now(UTC) + life,
        )
    )
    db.flush()
    subject = (
        "Your account: choose a password" if invitation else "Choose a new password"
    )
    create_dispatch(
        db,
        access.tenant_id,
        idempotency_key=f"portal-link:{hash_token(token)[:32]}",
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=access.email,
        subject=subject,
        text=f"{subject}\n\n{sign_in_url}?choose=1#{{secret}}\n",
        secret=token,
        template_provenance="kernel:portal_link",
        # sealed; replaced by "link sent" once finished (D-313)
        secret_until=datetime.now(UTC) + life,
    )


class InviteRefused(ValueError):
    """Why nobody was invited. ``code`` is one of ``choose``, ``not_theirs``,
    ``unconfirmed``, ``other_address``, ``somebody_else``, ``company``,
    ``person_off``, ``portal_shut``; ``choices`` are the addresses to choose from.
    ``address``: the existing sign-in's, where that is what isn't confirmed."""

    def __init__(
        self, code: str, choices: Sequence[str] = (), address: str = ""
    ) -> None:
        super().__init__(code)
        self.code, self.choices, self.address = code, tuple(choices), address


@dataclass(frozen=True, slots=True)
class Invited:
    party_id: UUID
    address: str
    #: They sign in with another address than the one asked for: it stays.
    kept: bool = False


def signin_choices(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """Where a password link may go: only what the person confirmed themselves,
    for every portal. Nothing without a module that records that."""
    book = address_confirmation.book()
    if book is None or book.own is None:
        return []
    return book.own(db, tenant_id, party_id)


def who_stays(db: Session, tenant_id: UUID, party_id: UUID) -> UUID:
    """The person kept where this one was put together with another."""
    book = address_confirmation.book()
    if book is None or book.stays is None:
        return party_id
    return book.stays(db, tenant_id, party_id)


def signs_in_with(db: Session, tenant_id: UUID, audience: str, party_id: UUID) -> str:
    """The address their sign-in is at, a withdrawn one's too: it moves only by
    its own press. "" where they have none."""
    access = db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.party_id == who_stays(db, tenant_id, party_id),
        )
    ).first()
    return "" if access is None else access.email


def invite(
    db: Session,
    *,
    tenant_id: UUID,
    audience: str,
    party_id: UUID,
    sign_in_url: str,
    address: str = "",
) -> Invited:
    """A portal sign-in and its link for one chosen person. Never makes a
    person, never moves an existing sign-in, never takes somebody else's
    address. It goes only to an address the person confirmed; where they have
    not, the caller asks them (the address book's ``ask``). The caller has asked
    the rights."""
    from dotmac_kernel.portal_switch import portal_open

    # nobody is asked or mailed about pages that answer "not found"
    if not portal_open(db, tenant_id, audience):
        raise InviteRefused("portal_shut")
    party_id = who_stays(db, tenant_id, party_id)
    # the person first: two presses give one sign-in
    person = db.scalar(
        select(Party)
        .where(Party.tenant_id == tenant_id, Party.id == party_id)
        .with_for_update()
    )
    if person is None:
        raise InviteRefused("person_off")
    if person.party_type != PartyType.person:
        raise InviteRefused("company")
    asked = normalize_email(address)
    access = db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.party_id == party_id,
        )
    ).first()
    allowed = signin_choices(db, tenant_id, party_id)
    if access is not None:
        if access.email not in allowed:
            raise InviteRefused("unconfirmed", allowed, address=access.email)
        chosen = access.email
    elif asked:
        if asked not in allowed:
            raise InviteRefused("not_theirs" if allowed else "unconfirmed", allowed)
        chosen = asked
    elif not allowed:
        raise InviteRefused("unconfirmed")
    elif len(allowed) == 1:
        chosen = allowed[0]
    else:
        raise InviteRefused("choose", allowed)
    if db.scalar(
        select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.email == chosen,
            PortalAccess.party_id != party_id,
        )
        .limit(1)
    ):
        raise InviteRefused("somebody_else")
    # a refusal undoes the access: a withdrawn one is not switched on again
    with db.begin_nested():
        try:
            row = give_access(
                db,
                tenant_id=tenant_id,
                audience=audience,
                party_id=party_id,
                email=chosen,
            )
        except OtherAddress:
            raise InviteRefused("other_address") from None
        if (
            access_of_party(
                db, tenant_id=tenant_id, audience=audience, party_id=party_id
            )
            is None
        ):
            raise InviteRefused("person_off")
    send_link(db, row, sign_in_url=sign_in_url, invitation=True)
    return Invited(party_id, chosen, kept=bool(asked) and asked != chosen)


def _confirmed_by_link(db: Session, tenant_id: UUID, access: PortalAccess) -> None:
    """The link went to exactly this address: the person showed it is theirs."""
    book = address_confirmation.book()
    if book is not None and book.signin is not None:
        book.confirmed(db, tenant_id, access.party_id, "email", access.email)


def set_password(
    db: Session, tenant: Tenant, *, audience: str, link: str, password: str
) -> bool:
    """Use a link. Signs nobody in; every portal session of the access ends."""
    spent = db.execute(
        update(PortalLink)
        .where(
            PortalLink.tenant_id == tenant.id,
            PortalLink.token_hash == hash_token(link),
            PortalLink.used_at.is_(None),
            PortalLink.expires_at > datetime.now(UTC),
        )
        .values(used_at=datetime.now(UTC))
        .returning(PortalLink.access_id, PortalLink.stamp)
        .execution_options(synchronize_session=False)
    ).first()
    if spent is None:
        return False
    access = db.scalars(
        select(PortalAccess)
        .where(
            PortalAccess.tenant_id == tenant.id,
            PortalAccess.id == spent.access_id,
            PortalAccess.audience == audience,
            PortalAccess.is_active.is_(True),
        )
        .with_for_update()
    ).first()
    if access is None or spent.stamp != _stamp(access):
        return False
    ask = _LETS_IN.get(audience)
    if ask is not None and not ask(db, tenant.id, access.party_id):
        return False
    access.password_hash = hash_password(password)
    db.flush()
    _confirmed_by_link(db, tenant.id, access)
    end_sessions(db, access)
    return True


__all__ = [
    "InviteRefused",
    "Invited",
    "invite",
    "signin_choices",
    "signs_in_with",
    "who_stays",
    "PORTAL_AUDIENCES",
    "PORTAL_SIGNIN_SURFACE",
    "OtherAddress",
    "PortalSource",
    "access_for",
    "access_lacked",
    "access_of_party",
    "admission_right",
    "check_password",
    "cookie_name",
    "end_sessions",
    "let_in_by",
    "shown_only_when",
    "give_access",
    "merge_access",
    "mark_second_step",
    "new_session",
    "own_sessions",
    "person_of",
    "person_works",
    "renew",
    "rights_of",
    "send_link",
    "set_password",
    "sign_out",
    "withdraw_access",
    "numbered_by",
    "numbers_of",
]
