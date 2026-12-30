"""Composed beside Party: a new staff record may name somebody not yet known,
made by the one road to a person. No sign-in is made; that is a later
invitation from the staff record."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PartyPerson, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_party import (
    BOTH_ON_STAFF,
    KEEP_THE_OTHER,
    MERGED_POINT,
    Merged,
    NewPerson,
    PartyChangeRefused,
    PartyInvariantError,
    PartyMergeRefused,
    PossibleDouble,
    Reach,
    birthdays_of,
    birthdays_on,
    identity_barred,
    make_person,
    normalised,
    note_work_address,
    opening_rights,
    set_birth_date,
    ways_seen,
)
from dotmac_party.models import PartyIdentity
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_people.birth_dates import BIRTH_DATES, BirthDates
from dotmac_people.coming_up import BIRTHDAYS, Birthdays
from dotmac_people.contracts import PeopleError
from dotmac_people.headcount import GENDER_POINT
from dotmac_people.leaving import NEW_PERSON, NewStaffPerson
from dotmac_people.models import Employee


def _find(ctx: ListContext, contact: str) -> list[tuple[UUID, str]]:
    """The persons who have exactly this phone or e-mail, whoever they are to the
    company; nothing else about them is said."""
    email = "@" in contact
    try:
        value = normalised("email" if email else "phone", contact)
    except PartyInvariantError:
        raise PeopleError("That is not a phone number or an e-mail address.") from None
    ways = ways_seen(ctx.tenant_id).subquery()
    held = Party.id.in_(
        select(ways.c.party_id).where(
            ways.c.channel.in_(("email",) if email else ("phone", "sms", "whatsapp")),
            ways.c.value == value,
        )
    )
    rows = ctx.db.execute(
        select(Party.id, Party.display_name)
        .join(PartyPerson, PartyPerson.party_id == Party.id)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Party.is_active.is_(True),
            or_(held, Party.email == value) if email else held,
        )
        .order_by(Party.id)
        .limit(2)
    )
    return [(row[0], row[1]) for row in rows]


def _make(
    ctx: ListContext,
    first: str,
    last: str,
    reach: Sequence[tuple[str, str]],
    somebody_else: bool,
) -> UUID:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    actor = ctx.db.get(Party, UUID(ctx.actor_id))
    if tenant is None or actor is None:
        raise PeopleError("Who is adding them is not there.")
    try:
        return make_person(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda code: authorize_party(
                ctx.db, tenant=tenant, party=actor, code=code
            ),
            actor=actor.id,
            person=NewPerson(
                first,
                last,
                tuple(Reach(channel, value) for channel, value in reach),
                confirmed_new=somebody_else,
            ),
        )
    except PossibleDouble:
        raise PeopleError(
            "Somebody with this name, phone or e-mail is here. Type their own "
            "phone or e-mail and use them, or tick 'Somebody else with the same name'."
        ) from None
    except PartyInvariantError:
        raise PeopleError("That is not a phone number or an e-mail address.") from None


def _confirm(ctx: ListContext, party_id: UUID, address: str) -> None:
    try:
        note_work_address(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=party_id,
            actor=UUID(ctx.actor_id),
            value=address,
        )
    except ValueError:
        raise PeopleError("That is not an e-mail address.") from None


def _record_born(ctx: ListContext, party_id: UUID, born: date) -> bool:
    try:
        set_birth_date(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            party_id=party_id,
            born=born,
        )
    except (PartyChangeRefused, PartyInvariantError, ValueError):
        return False
    return True


def _born(
    db: Session, tenant_id: UUID, party_ids: Sequence[UUID], viewer: Any
) -> Mapping[UUID, date]:
    said = db.execute(
        select(PartyIdentity.party_id, PartyIdentity.date_of_birth).where(
            PartyIdentity.tenant_id == tenant_id,
            PartyIdentity.party_id.in_(list(party_ids)),
            PartyIdentity.date_of_birth.is_not(None),
        )
    ).all()
    if is_super_administrator(db, tenant_id, viewer.person_id):
        return dict(said)
    # who the person is otherwise may keep it: the same question as writing
    return {
        party_id: born
        for party_id, born in said
        if not identity_barred(db, tenant_id, party_id, viewer.holds)
    }


def _staff_stays(db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID) -> None:
    """A staff record never moves in a merge: the one who has it stays."""
    held = set(
        db.scalars(
            select(Employee.party_id).where(
                Employee.tenant_id == tenant_id,
                Employee.party_id.in_((keep_id, drop_id)),
            )
        )
    )
    if drop_id in held:
        raise PartyMergeRefused(BOTH_ON_STAFF if keep_id in held else KEEP_THE_OTHER)


def _on_staff(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """A staff record, ended ones too."""
    found = select(Employee.id).where(
        Employee.tenant_id == tenant_id, Employee.party_id == party_id
    )
    return db.scalar(found.limit(1)) is not None


class _Genders:
    """For the staff numbers: gender as Party's identity details hold it."""

    #: Numbers only; it opens nobody's identity details.
    right = "party.identity.count"

    def genders(
        self, db: Session, tenant_id: UUID, parties: Sequence[UUID]
    ) -> dict[UUID, str]:
        rows = db.execute(
            select(PartyIdentity.party_id, PartyIdentity.gender).where(
                PartyIdentity.tenant_id == tenant_id,
                PartyIdentity.party_id.in_(list(parties)),
                PartyIdentity.gender.is_not(None),
            )
        ).all()
        return {row[0]: row[1] for row in rows}


module = ModuleManifest(
    code="people_party",
    version="0.1.0",
    dependencies=("people", "party"),
    contributions=(
        Contribution(
            NEW_PERSON,
            NewStaffPerson(
                "party", _make, _confirm, _find, asks_rights=("party.party.read",)
            ),
        ),
        Contribution(
            BIRTH_DATES,
            # who may see a birth date depends on every opener of the person
            BirthDates("party", _record_born, _born, opening_rights),
        ),
        Contribution(
            MERGED_POINT,
            Merged(
                "people.staff_record",
                _staff_stays,
                right="people.employee.change",
                about=_on_staff,
            ),
        ),
        Contribution(BIRTHDAYS, Birthdays("party", birthdays_on, birthdays_of)),
        Contribution(GENDER_POINT, Partner("party", _Genders())),
    ),
)

__all__ = ["module"]
