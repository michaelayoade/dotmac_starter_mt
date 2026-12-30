"""The grants a licence is issued for: the control plane's sealed allocations."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_entitlement_allocation import facts, service
from dotmac_licensing.host import LicensingHost, install_licensing_host
from dotmac_licensing.ports import LicensableGrant, LicensedCapability
from sqlalchemy.orm import Session


def _moment(value: object) -> datetime | None:
    return None if not value else datetime.fromisoformat(str(value))


class Allocations:
    def choices(self, db: Session) -> list[tuple[str, str]]:
        page = service.list_allocations(db, facts.AllocationFilter(sealed=True))
        return [
            (str(a.id), f"{a.customer_ref}: {a.product_code}") for a in page.allocations
        ]

    def grant(
        self, db: Session, allocation_ref: str, terms: Mapping[str, Any]
    ) -> LicensableGrant:
        record = service.get_allocation(db, UUID(allocation_ref))
        if record is None:
            raise ValueError("there is no such allocation")
        # Refuses an unfinished write, and says the product it was checked for.
        product = service.allocation_product(db, record.id)
        return LicensableGrant(
            subject_ref=record.customer_ref,
            product_code=product,
            capabilities=tuple(
                LicensedCapability(
                    code=entry.capability_code, limits={"quantity": entry.quantity}
                )
                for entry in record.entries
            ),
            agreement_ref=str(record.contract_ref),
            allocation_ref=str(record.id),
            valid_from=_moment(terms.get("valid_from")),
            valid_until=_moment(terms.get("valid_until")),
            grace_days=int(terms.get("grace_days") or 0),
            deployment_ref=terms.get("deployment_ref"),
        )


def install() -> None:
    install_licensing_host(LicensingHost(grants=Allocations()))
