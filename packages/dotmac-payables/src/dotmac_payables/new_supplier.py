"""A new supplier on its own page (D-1398): a company or person already known, or
a new one with a name, phone and e-mail, made together with its terms. A person
who works alone is made as a person (D-1581)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.models import PartyType
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_party import (
    NewCompany,
    NewPerson,
    PartyInvariantError,
    PossibleDouble,
    Reach,
    find_doubles,
    make_company,
    make_person,
)
from sqlalchemy.orm import Session

from dotmac_payables.records import SupplierTerms


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"payables.new_supplier.{name}", said)


COMPANY: Final = "company"
PERSON: Final = "person"
_WHICH: Final = _words("which", "Choose a supplier, or give a new name")
_REACH: Final = _words("reach", "The e-mail or phone is not a usable one")
NAMES: Final = _words(
    "names", "A last name is for a person, and a first name has at most 100 letters"
)
_LIKELY: Final = (
    "One like this already exists: {names}. Choose it, or tick This is a new one"
)
_NEW: Final = ("name", "last_name", "phone", "email")

ASK: Final = (
    ActionField(
        # not the column's own name: a question can't be named like a field
        "existing_supplier",
        _words("supplier", "Supplier"),
        kind="record",
        record="party.party",
        fills="supplier",
    ),
    ActionField(
        "made_as",
        _words("made_as", "Company or person"),
        "select",
        options=(
            (COMPANY, _words("company", "Company")),
            (PERSON, _words("person", "Person")),
        ),
        default=COMPANY,
    ),
    ActionField(
        "name",
        _words("name", "Or a new name (of a person: the first name)"),
        max_length=200,
    ),
    ActionField(
        "last_name", _words("last_name", "Last name, of a person"), max_length=100
    ),
    ActionField("phone", _words("phone", "Its phone"), max_length=60),
    ActionField("email", _words("email", "Its e-mail"), kind="email"),
    ActionField("another", _words("another", "This is a new one"), "checkbox"),
)
REFUSALS: Final = (_WHICH, _REACH, NAMES)


class WrongNames(ValueError):
    """The names don't fit what is to be made."""


def names_fit(made_as: str, name: str, last_name: str) -> bool:
    """Nothing is cut and nothing guessed."""
    if made_as == COMPANY:
        return not last_name
    return made_as == PERSON and len(name) <= 100


def make_new(
    db: Session,
    *,
    tenant_id: UUID,
    can: Callable[[str], bool],
    actor: UUID,
    made_as: str,
    name: str,
    last_name: str,
    reach: tuple[Reach, ...],
    another: bool = False,
    registered_name: str = "",
) -> UUID:
    """A new company or person for the form and the file alike. Somebody there
    already is looked for among both kinds, unless ``another``."""
    made_as = made_as or COMPANY
    if not names_fit(made_as, name, last_name):
        raise WrongNames(made_as)
    scope = TenantScope(tenant_id)
    person = NewPerson(name, last_name, reach, confirmed_new=True)
    if not another:
        shown = person.shown if made_as == PERSON else name
        # who was entered as the other kind before is not made a second time
        found = [
            one
            for kind in (PartyType.person, PartyType.organization)
            for one in find_doubles(
                db, scope=scope, can=can, kind=kind, name=shown, reach=reach
            )
        ]
        if found:
            raise PossibleDouble(tuple(found))
    if made_as == PERSON:
        return make_person(db, scope=scope, can=can, actor=actor, person=person)
    return make_company(
        db,
        scope=scope,
        can=can,
        actor=actor,
        company=NewCompany(
            name=name,
            registered_name=registered_name,
            reach=reach,
            confirmed_new=True,
        ),
    )


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    kept = dict(values)
    known = kept.pop("existing_supplier", None)
    made_as = str(kept.pop("made_as", None) or "")
    name, last_name, phone, email = (
        (str(kept.pop(n, None) or "")).strip() for n in _NEW
    )
    another = bool(kept.pop("another", False))
    # one or the other: never a guess which was meant
    named = bool(name or last_name)
    if bool(known) == named or (known and (phone or email)):
        raise ActionRefused(_WHICH)
    if not known:
        try:
            known = make_new(
                ctx.db,
                tenant_id=ctx.tenant_id,
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                made_as=made_as,
                name=name,
                last_name=last_name,
                reach=tuple(
                    Reach(channel, value)
                    for channel, value in (("phone", phone), ("email", email))
                    if value
                ),
                another=another,
            )
        except WrongNames:
            raise ActionRefused(NAMES) from None
        except PossibleDouble as double:
            names = ", ".join(shown for _, shown in double.candidates)
            raise SaidRefusal(_LIKELY.format(names=names)) from None
        except PartyInvariantError:
            raise ActionRefused(_REACH) from None
    ctx.db.add(
        SupplierTerms(
            id=record_id,
            tenant_id=ctx.tenant_id,
            supplier=UUID(str(known)),
            **kept,
        )
    )
    ctx.db.flush()
