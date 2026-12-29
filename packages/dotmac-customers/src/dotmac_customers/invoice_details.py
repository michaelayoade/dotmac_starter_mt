"""A customer as an invoice names them, handed to whoever makes one."""

from __future__ import annotations

from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import Partner
from dotmac_kernel.places import Level, Place
from dotmac_party import tax_number_for_invoice
from sqlalchemy.orm import Session

from dotmac_customers import points
from dotmac_customers.models import CustomerAccount, CustomerAddress


class _CustomerDetails:
    def details(
        self, db: Session, tenant_id: UUID, customer_id: UUID
    ) -> dict[str, str | None] | None:
        """Name and main address today; None where either is missing. The post
        address first, else any main one."""
        account = db.get(CustomerAccount, customer_id)
        if account is None or account.tenant_id != tenant_id:
            return None
        address = db.scalars(
            sa.select(CustomerAddress)
            .where(
                CustomerAddress.tenant_id == tenant_id,
                CustomerAddress.account_id == customer_id,
                CustomerAddress.main.is_(True),
                CustomerAddress.in_use.is_(True),
            )
            .order_by(
                (CustomerAddress.use_code == points.POST.code).desc(),
                CustomerAddress.id,
            )
            .limit(1)
        ).first()
        if address is None:
            return None
        places: dict[Level, Place] = {}
        place = db.get(Place, address.area_id)
        while place is not None and place.tenant_id == tenant_id:
            places[Level(place.level)] = place
            place = db.get(Place, place.parent) if place.parent else None
        area = places.get(Level.AREA)
        district = places.get(Level.LOCAL_GOVERNMENT)
        state = places.get(Level.STATE)
        country = places.get(Level.COUNTRY)
        code = "" if country is None else str(country.official_code or "")
        street = f"{address.house_number or ''} {address.street}".strip()
        town = (area.city or area.name) if area is not None else None
        return {
            "name": account.display_name,
            "tax_number": tax_number_for_invoice(
                db, tenant_id=tenant_id, party_id=account.party_id
            )
            or None,
            "line_one": street,
            "line_two": None if area is None else area.name,
            "city": town or (None if district is None else district.name),
            "region": None if state is None else state.name,
            "postal_code": address.postcode,
            "country_code": code if len(code) == 2 else None,
        }


PARTNER: Final = Partner("customers", _CustomerDetails())

__all__ = ["PARTNER"]
