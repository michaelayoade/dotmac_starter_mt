"""What other modules may ask of party. They get names and ids, never a table."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_party.contracts import ContactVerificationStatus
from dotmac_party.models import CompanyContact, PartyContactPoint, PartyMerge


def not_merged_away(tenant_id: UUID) -> sa.ColumnElement[bool]:
    """The way's record doesn't stand as merged into another (D-1598): what both
    records had stays on the old one as history and counts for nobody there. For
    party's own queries over its contact ways."""
    return PartyContactPoint.party_id.not_in(
        sa.select(PartyMerge.merged_party_id).where(PartyMerge.tenant_id == tenant_id)
    )


def ways_seen(tenant_id: UUID, *, ended: bool = False) -> sa.Select[Any]:
    """The contact ways of one company: ``id, tenant_id, party_id, channel, value``
    (as ``normalised``), ``shown`` (as typed, else the value), ``main, active,
    claimed, confirmed_by, confirmed_at, created_at, changed_at``. Only active
    ones unless ``ended``. ``claimed`` is also true for a way opened by a yes to
    offers. A record merged into another has none. No yes or no to offers, no
    provider and no foreign id: for a yes or no ask the functions that are there.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    p = PartyContactPoint
    asked = sa.select(
        p.id,
        p.tenant_id,
        p.party_id,
        p.channel_type.label("channel"),
        p.normalized_value.label("value"),
        sa.func.coalesce(sa.func.nullif(p.display_value, ""), p.normalized_value).label(
            "shown"
        ),
        p.is_primary.label("main"),
        p.is_active.label("active"),
        (p.verification_status == ContactVerificationStatus.PENDING.value).label(
            "claimed"
        ),
        p.verification_source.label("confirmed_by"),
        p.verified_at.label("confirmed_at"),
        p.created_at,
        p.updated_at.label("changed_at"),
    ).where(p.tenant_id == tenant_id, not_merged_away(tenant_id))
    return asked if ended else asked.where(p.is_active.is_(True))


def company_people(tenant_id: UUID) -> sa.Select[Any]:
    """The people of companies, active contacts only: ``tenant_id, company_id,
    person_id``. A person can stand there twice: use it in ``in_`` or
    ``exists``, never to count.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    c = CompanyContact
    return sa.select(
        c.tenant_id,
        c.company_party_id.label("company_id"),
        c.person_party_id.label("person_id"),
    ).where(c.tenant_id == tenant_id, c.active.is_(True))


def merged_from(db: Session, tenant_id: UUID, party_id: UUID) -> tuple[UUID, ...]:
    """Everybody put into ``party_id``, also through several merges, nearest
    first, without itself; nobody: empty. The other direction is
    ``merged_into``.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    found: dict[UUID, None] = {}
    level = [party_id]
    while level:
        rows = db.scalars(
            sa.select(PartyMerge.merged_party_id)
            .where(
                PartyMerge.tenant_id == tenant_id,
                PartyMerge.kept_party_id.in_(level),
            )
            .order_by(PartyMerge.merged_party_id)
        )
        level = [one for one in rows if one != party_id and one not in found]
        found.update(dict.fromkeys(level))
    return tuple(found)


__all__ = ["company_people", "merged_from", "not_merged_away", "ways_seen"]
