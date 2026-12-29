"""A company contact on its own page (D-1398): a person already known, or a new
one with a name and a way to reach them, saved in one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_party import directory
from dotmac_party.contracts import PartyInvariantError, PossibleDouble
from dotmac_party.models import CompanyContact

_WHICH: Final = T("party.new_contact.which", "Choose a person, or give a new name")
_NO_REACH: Final = T("party.new_contact.no_reach", "Give a phone or an e-mail")
_REACH: Final = T("party.new_contact.reach", "The e-mail or phone is not a usable one")
_LIKELY: Final = (
    "A person like this already exists: {names}. Choose them, or tick This is "
    "somebody else"
)
_NEW: Final = ("first_name", "last_name", "phone", "email")


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(name, T(f"party.new_contact.{name}", label), kind, **more)


ASK: Final = (
    _ask(
        # not the column's own name: a question can't be named like a field
        "existing_person",
        "Person",
        "record",
        record="party.party",
        fills="person_party_id",
    ),
    _ask("first_name", "Or a new person's first name", max_length=100),
    _ask("last_name", "Last name", max_length=100),
    _ask("phone", "Phone", max_length=60),
    _ask("email", "E-mail", "email"),
    _ask("another", "This is somebody else", "checkbox"),
)
REFUSALS: Final = (_WHICH, _NO_REACH, _REACH)


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    kept = dict(values)
    known = kept.pop("existing_person", None)
    first, last, phone, email = ((str(kept.pop(n, None) or "")).strip() for n in _NEW)
    another = bool(kept.pop("another", False))
    named = bool(first or last)
    # one or the other: never a guess which was meant
    if bool(known) == named or (known and (phone or email)):
        raise ActionRefused(_WHICH)
    if not known:
        if not (phone or email):
            raise ActionRefused(_NO_REACH)
        try:
            known = directory.make_person(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                person=directory.NewPerson(
                    first,
                    last,
                    reach=tuple(
                        directory.Reach(channel, value)
                        for channel, value in (("phone", phone), ("email", email))
                        if value
                    ),
                    confirmed_new=another,
                ),
            )
        except PossibleDouble as double:
            names = ", ".join(shown for _, shown in double.candidates)
            raise SaidRefusal(_LIKELY.format(names=names)) from None
        except PartyInvariantError:
            raise ActionRefused(_REACH) from None
    ctx.db.add(
        CompanyContact(
            id=record_id,
            tenant_id=ctx.tenant_id,
            person_party_id=UUID(str(known)),
            **kept,
        )
    )
    ctx.db.flush()
