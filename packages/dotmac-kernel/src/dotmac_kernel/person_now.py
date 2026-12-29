"""Who a person is now, for work done away from their request: a job or task
that acts for them.

Active, not held (suspended or on leave) and with the rights they have at this
moment, as one audience: the one the work was asked in. Someone who is staff and
a customer is answered as one of the two, never both. An app with its own
sign-in answers it in its ``PersonSource``, as
``person_now(db, tenant_id, person_id, audience)``. No audience or no answer
means no rights.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel import access_holds, role_rights
from dotmac_kernel.declared_names import RIGHT, wrong_names
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import AUDIENCES, CUSTOMER, STAFF

_LOG = logging.getLogger(__name__)

_source: Any = None
_service_actors: Any = None
_service_ids: Any = None

#: ``session_ref`` of an actor that is not a person.
SERVICE_REF = "service:"


def install_service_actors(source: Any, ids: Any = None) -> None:
    """Who answers for an actor that is not a person (it has no sign-in, no role
    and is in no list of people): ``source(db, tenant_id, actor_id)`` gives a
    staff ``SignedInPerson`` whose ``session_ref`` starts ``SERVICE_REF`` and
    who holds no more than the rights derived for it, or None. Asked only
    where no person answers to the id. ``ids(db, tenant_id)`` names them all,
    for who counts what each person did."""
    global _service_actors, _service_ids
    _service_actors, _service_ids = source, ids


def service_actor_ids(db: Session, tenant_id: UUID) -> frozenset[UUID]:
    """The actors that are not persons: what one of them did, nobody did."""
    return (
        frozenset() if _service_ids is None else frozenset(_service_ids(db, tenant_id))
    )


def _service_actor(
    db: Session, tenant_id: UUID, person_id: UUID, audience: str
) -> SignedInPerson | None:
    if _service_actors is None or audience != STAFF:
        return None
    found = _service_actors(db, tenant_id, person_id)
    if not isinstance(found, SignedInPerson) or found.all_permissions:
        return None
    if found.id != person_id or found.tenant_id != tenant_id:
        return None
    return found if (found.session_ref or "").startswith(SERVICE_REF) else None


def install_person_source(source: Any) -> None:
    """The app's bound ``PersonSource``, or None for the kernel's own sign-in.
    Said where the app is put together, so that workers ask the same one."""
    global _source
    _source = source


def own_sign_in() -> bool:
    """Whether the app brings its own people: they need not be parties."""
    return _source is not None


def person_now(
    db: Session, tenant_id: UUID, person_id: UUID, audience: str | None
) -> SignedInPerson | None:
    """The person as ``audience``, with that audience's rights as they are now,
    or None: gone, switched off, held, no account there, or nobody can say."""
    if audience not in AUDIENCES:
        return None
    if _source is not None:
        ask = getattr(_source, "person_now", None)
        found = None if ask is None else ask(db, tenant_id, person_id, audience)
        if found is None:
            return _service_actor(db, tenant_id, person_id, audience)
        if not isinstance(found, SignedInPerson) or found.audience != audience:
            return None
        if found.id != person_id or found.tenant_id != tenant_id or found.read_only:
            return None
        return _switched(db, tenant_id, found)
    party = db.get(Party, person_id, populate_existing=True)
    if party is None:
        return _service_actor(db, tenant_id, person_id, audience)
    if (
        party.tenant_id != tenant_id
        or party.party_type != PartyType.person
        or not party.is_active
        or access_holds.current(db, tenant_id, person_id) is not None
    ):
        return None
    if audience != STAFF:
        return _portal_person(db, party, audience)
    return SignedInPerson(
        id=person_id,
        tenant_id=tenant_id,
        display_name=party.display_name,
        email=party.email,
        audience=STAFF,
        permissions=role_rights.held_codes(db, tenant_id, person_id)
        & active_permissions().codes(),
    )


def _switched(db: Session, tenant_id: UUID, person: SignedInPerson) -> SignedInPerson:
    """A customer of an app's own sign-in passes the switches too."""
    if person.audience != CUSTOMER:
        return person
    from dotmac_kernel.outside_switches import closed_rights

    closed = closed_rights(db, tenant_id)
    return replace(person, permissions=frozenset(person.permissions) - closed)


def holders(db: Session, tenant_id: UUID, code: str) -> tuple[SignedInPerson, ...]:
    """The active staff who hold ``code`` right now, Super administrators
    included, by name. **For telling people, never for deciding access**: an
    action asks the signed-in person's own right.

    In an app with its own people, its `PersonSource` says who each is now. It
    may list the holders with an optional ``people_with(db, tenant_id, code)``
    (their ids); without it, the people the kernel's roles name are asked.

    "Nobody" lets a person decide about themselves, so a right that no module of
    this application declares raises; a right of a module that is not installed
    has no holders."""
    if not active_permissions().is_declared(code):
        if wrong := wrong_names(RIGHT, [code]):
            raise LookupError(wrong[0])
        return ()
    ask = None if _source is None else getattr(_source, "people_with", None)
    ids = (
        role_rights.active_with(db, tenant_id, code)
        if ask is None
        else set(ask(db, tenant_id, code))
    )
    found = (person_now(db, tenant_id, person_id, STAFF) for person_id in ids)
    held = tuple(
        sorted(
            (
                person
                for person in found
                if person is not None
                and (person.all_permissions or code in person.permissions)
            ),
            key=lambda person: (person.display_name or "", str(person.id)),
        )
    )
    if _source is not None and ask is None and not held:
        # else nobody being told is silent
        _LOG.warning("who holds %s: the app's sign-in can't say", code)
    return held


def _portal_person(db: Session, party: Party, audience: str) -> SignedInPerson | None:
    """A portal account's person: that portal's rights only, never a role's."""
    from dotmac_kernel.portal_auth import access_of_party, open_rights

    access = access_of_party(
        db, tenant_id=party.tenant_id, audience=audience, party_id=party.id
    )
    if access is None:
        return None
    return SignedInPerson(
        id=party.id,
        tenant_id=party.tenant_id,
        display_name=party.display_name,
        email=party.email,
        audience=audience,
        permissions=open_rights(db, party.tenant_id, audience),
    )


__all__ = [
    "SERVICE_REF",
    "holders",
    "install_person_source",
    "install_service_actors",
    "own_sign_in",
    "person_now",
    "service_actor_ids",
]
