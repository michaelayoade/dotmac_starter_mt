"""The one contact reader: how to reach people, and who is reached at a phone
number or e-mail address. Nobody else keeps a copy of either.

A search is for a whole number or a whole address, by equality on the index of
the contact ways, so it stays fast however many people there are. Who asks holds
`WAYS_READ`; the caller checks it. A value only claimed (taken from somebody's
message) or ended is neither given nor found.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels, phone_numbers
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_party.contracts import Way
from dotmac_party.directory import CLAIMED
from dotmac_party.models import PartyContactPoint

WAYS_READ: Final = "party.contact_point.read"
_PHONE_TEXT: Final = re.compile(r"\+?[0-9 ().\-/]+")
_EMAIL_TEXT: Final = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_FEWEST_DIGITS: Final = 7


def is_address(text: str) -> str:
    """ "phone" or "email" where the words are a whole one; empty otherwise."""
    said = text.strip()
    if _EMAIL_TEXT.fullmatch(said):
        return channels.EMAIL
    digits = sum(c in "0123456789" for c in said)
    if digits >= _FEWEST_DIGITS and _PHONE_TEXT.fullmatch(said):
        return channels.PHONE
    return ""


def phone_forms(typed: str, country: str, trunk: str) -> frozenset[str]:
    """Every way the number typed may stand kept: numbers are kept as they were
    given, with or without the country code, "+", "00" or the trunk prefix."""
    digits = "".join(c for c in typed if c in "0123456789")
    country = country.strip()
    trunk = trunk.strip()
    forms = {digits, "+" + digits}
    if typed.strip().startswith("+"):
        whole = digits
    elif digits.startswith("00"):
        whole = digits[2:]
    elif (
        country
        and digits.startswith(country)
        and (len(digits) - len(country) >= _FEWEST_DIGITS)
    ):
        whole = digits
    elif country:
        whole = country + digits.removeprefix(trunk)
    else:
        whole = ""
    if whole:
        forms |= {whole, "+" + whole, "00" + whole}
        if country and whole.startswith(country):
            national = whole.removeprefix(country)
            forms |= {national, trunk + national}
    return frozenset(forms)


def _channels(address: str) -> list[str]:
    """The channels that are reached at this kind of address."""
    found = {
        code for code, one in channels.declared().items() if one.address == address
    }
    return sorted({address, *found})


def _kept(tenant_id: UUID) -> tuple[Any, ...]:
    return (
        PartyContactPoint.tenant_id == tenant_id,
        PartyContactPoint.is_active.is_(True),
        PartyContactPoint.verification_status != CLAIMED,
    )


def _ids(said: Iterable[object]) -> list[UUID]:
    found: list[UUID] = []
    for one in said:
        try:
            found.append(UUID(str(one)))
        except ValueError:
            continue
    return found


class ContactReader:
    """What a list, a search box and a preview ask."""

    def is_address(self, text: str) -> bool:
        return bool(is_address(text))

    def for_parties(
        self, db: Session, scope: Any, party_ids: Sequence[str]
    ) -> dict[str, list[Way]]:
        """Phones and e-mail addresses of each, the main one first."""
        wanted = _ids(party_ids)
        if not wanted:
            return {}
        kinds = {
            code: address
            for address in (channels.PHONE, channels.EMAIL)
            for code in _channels(address)
        }
        rows = db.execute(
            sa.select(
                PartyContactPoint.party_id,
                PartyContactPoint.channel_type,
                PartyContactPoint.display_value,
                PartyContactPoint.normalized_value,
            )
            .where(
                *_kept(scope.tenant_id),
                PartyContactPoint.party_id.in_(wanted),
                PartyContactPoint.channel_type.in_(kinds),
            )
            .order_by(
                # a phone before what only happens to use its number
                sa.case((PartyContactPoint.channel_type == channels.PHONE, 0), else_=1),
                PartyContactPoint.is_primary.desc(),
                PartyContactPoint.created_at,
            )
        )
        found: dict[str, list[Way]] = {}
        for party_id, channel, shown, value in rows:
            found.setdefault(str(party_id), []).append(
                Way(kinds[channel], shown or value)
            )
        return found

    def find_party_ids(
        self, db: Session, scope: Any, text: str, limit: int
    ) -> Sequence[str]:
        """Who is reached at this whole number or address; nobody for other
        words."""
        kind = is_address(text)
        if not kind:
            return ()
        values: Collection[str]
        if kind == channels.EMAIL:
            values = [text.strip().lower()]
        else:
            tenant_id = scope.tenant_id
            values = phone_forms(
                text,
                resolve(db, phone_numbers.COUNTRY_CODE, tenant_id=tenant_id),
                resolve(db, phone_numbers.TRUNK_PREFIX, tenant_id=tenant_id),
            )
        rows = db.scalars(
            sa.select(PartyContactPoint.party_id)
            .where(
                *_kept(scope.tenant_id),
                PartyContactPoint.channel_type.in_(_channels(kind)),
                PartyContactPoint.normalized_value.in_(sorted(values)),
            )
            .distinct()
            .limit(limit)
        )
        return [str(party_id) for party_id in rows]


__all__ = ["WAYS_READ", "ContactReader", "is_address", "phone_forms"]
