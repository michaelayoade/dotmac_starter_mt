"""What a campaign on a date of each person can ask of services. Runs exactly
when subscriptions, customers and party run."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_customers.by_party import of_accounts
from dotmac_kernel.modules import ModuleManifest
from dotmac_party import dates
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.statuses import SubscriptionStatus

_CUT_OFF = ("blocked", "suspended", "stopped", "disabled")


def _service_started(
    db: Session, tenant_id: UUID, day: date, leap: str
) -> dict[UUID, date]:
    found: dict[UUID, date] = {}
    rows = db.execute(
        of_accounts(
            tenant_id,
            SubscriptionContract.customer_id,
            SubscriptionContract.started_on,
        ).where(
            SubscriptionContract.ended_on.is_(None),
            dates.falls_on(SubscriptionContract.started_on, day, leap),
        )
    )
    for party, started in rows:
        found[party] = min(started, found.get(party, started))
    return found


def _with_service(
    db: Session, tenant_id: UUID, ids: Sequence[UUID], *where: Any
) -> set[UUID]:
    theirs = of_accounts(
        tenant_id, SubscriptionContract.customer_id, SubscriptionContract.id
    )
    rows = db.execute(
        theirs.where(
            theirs.selected_columns.party_id.in_(ids),
            SubscriptionContract.ended_on.is_(None),
            *where,
        )
    )
    return {party for party, _ in rows}


def _cut_off(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    stopped = [SubscriptionStatus(value) for value in _CUT_OFF]
    return _with_service(db, tenant_id, ids, SubscriptionContract.status.in_(stopped))


def _plans(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    rows = db.execute(
        select(Offer.id, Offer.name)
        .where(Offer.tenant_id == tenant_id)
        .order_by(Offer.name)
    )
    return [(str(plan), name) for plan, name in rows]


def _on_plan(
    db: Session, tenant_id: UUID, ids: Sequence[UUID], value: str
) -> set[UUID]:
    """A live service whose terms in force are of this plan."""
    on = (
        select(SubscriptionContractVersion.contract_id)
        .join(
            SubscriptionContractLine,
            SubscriptionContractLine.contract_version_id
            == SubscriptionContractVersion.id,
        )
        .join(
            OfferVersion,
            OfferVersion.id == SubscriptionContractLine.offer_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.state == "effective",
            OfferVersion.offer_id == UUID(value),
        )
    )
    return _with_service(db, tenant_id, ids, SubscriptionContract.id.in_(on))


dates.offer(
    dates.PersonDate("service_started", "Service started", _service_started),
    dates.Leave("cut_off", _cut_off),
    dates.Narrow("plan", _plans, _on_plan),
)

module = ModuleManifest(
    code="subscriptions_dates",
    version="0.1.0",
    joins=("subscriptions", "customers", "party"),
    effects=("none",),
)

__all__ = ["module"]
