"""What other modules may ask of customers. They get named columns, never a
table."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_party import company_people

from dotmac_customers.models import (
    CustomerAccount,
    CustomerAddress,
    CustomerContact,
)


def accounts_seen(tenant_id: UUID) -> sa.Select[Any]:
    """All customer accounts of one company, closed ones too: ``tenant_id, id,
    number, name, party_id, status, customer_since, created_at, closed_unused``.

    ``status`` and ``closed_unused`` are for conditions: shown only behind
    ``customers.read`` or the right the place has today.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    a = CustomerAccount
    return sa.select(
        a.tenant_id,
        a.id,
        a.account_number.label("number"),
        a.display_name.label("name"),
        a.party_id,
        a.status,
        a.customer_since,
        a.created_at,
        a.closed_unused,
    ).where(a.tenant_id == tenant_id)


def people_reached(tenant_id: UUID) -> sa.CompoundSelect[Any]:
    """Who is a customer or is written to for one, ``account_id, person_id``: the
    account's own party, its active contacts and a company's active people;
    closed accounts too. No name: join ``accounts_seen`` for it, after the right
    that shows it.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    a, c = CustomerAccount, CustomerContact
    of_company = company_people(tenant_id).subquery()
    return sa.union(
        sa.select(a.id.label("account_id"), a.party_id.label("person_id")).where(
            a.tenant_id == tenant_id, a.party_id.is_not(None)
        ),
        sa.select(c.account_id, c.party_id).where(
            c.tenant_id == tenant_id, c.active.is_(True), c.party_id.is_not(None)
        ),
        sa.select(a.id, of_company.c.person_id)
        .join(of_company, of_company.c.company_id == a.party_id)
        .where(a.tenant_id == tenant_id),
    )


def addresses_seen(tenant_id: UUID) -> sa.Select[Any]:
    """The service addresses of one company, those out of use too: ``tenant_id,
    id, account_id, area_id, street, house_number, postcode, latitude,
    longitude, use_code, main, in_use``. No directions, label or old address.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    a = CustomerAddress
    return sa.select(
        a.tenant_id,
        a.id,
        a.account_id,
        a.area_id,
        a.street,
        a.house_number,
        a.postcode,
        a.latitude,
        a.longitude,
        a.use_code,
        a.main,
        a.in_use,
    ).where(a.tenant_id == tenant_id)


__all__ = ["accounts_seen", "addresses_seen", "people_reached"]
