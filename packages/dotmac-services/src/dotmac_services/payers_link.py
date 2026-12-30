"""Who pays a service's use above the allowance, and by which plan. Runs exactly
when services, subscriptions, billing and usage rating all run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_billing import get_effective_account_terms
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_subscriptions.handover_checks import USE_OF_SERVICE_POINT
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionHandover,
    SubscriptionHandoverLine,
)
from dotmac_usage_rating.periods import PAYERS_POINT, Payer
from dotmac_usage_rating.unfinished import (
    charged_up_to,
    read_this_month,
    unfinished,
)
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance


def last_line(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> SubscriptionContractLine | None:
    return db.scalar(
        select(SubscriptionContractLine)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
        .order_by(SubscriptionContractVersion.version.desc())
        .limit(1)
    )


def _nobody_for(db: Session, tenant_id: UUID, contract: Any) -> date | None:
    """The month charging moved here in, where the handover that set the first
    day here kept the answer that nobody charges its extra use."""
    since = getattr(contract, "usage_here_from", None)
    if since is None:
        return None
    line = SubscriptionHandoverLine
    said = db.scalar(
        select(line.id)
        .join(
            SubscriptionHandover,
            and_(
                SubscriptionHandover.tenant_id == line.tenant_id,
                SubscriptionHandover.id == line.handover_id,
            ),
        )
        .where(
            line.tenant_id == tenant_id,
            SubscriptionHandover.contract_id == contract.id,
            line.part == "usage",
            line.last_day == since - timedelta(days=1),
            line.charged_elsewhere.is_(False),
        )
        .limit(1)
    )
    return None if said is None else since.replace(day=1)


class Payers:
    def elsewhere(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        service = db.get(ServiceInstance, service_id)
        if service is None or service.subscription_id is None:
            return False
        contract = db.get(SubscriptionContract, service.subscription_id)
        return getattr(contract, "charged_elsewhere", False) is True

    def plan_id(self, db: Session, tenant_id: UUID, code: str) -> UUID | None:
        return db.scalar(
            select(Offer.id).where(Offer.tenant_id == tenant_id, Offer.code == code)
        )

    def planned(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, UUID, UUID]]:
        found = []
        for service in db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
                ServiceInstance.subscription_id.is_not(None),
                ServiceInstance.customer_id.is_not(None),
            )
        ):
            line = last_line(db, tenant_id, service.subscription_id)
            version = None if line is None else line.offer_version_id
            held = None if version is None else db.get(OfferVersion, version)
            if held is not None:
                found.append((service.id, service.customer_id, held.offer_id))
        return found

    def payer(self, db: Session, tenant_id: UUID, service_id: UUID) -> Payer | None:
        service = db.get(ServiceInstance, service_id)
        if service is None or service.subscription_id is None:
            return None
        contract = db.get(SubscriptionContract, service.subscription_id)
        if contract is None or contract.billing_account_id is None:
            return None
        # another system charges it: no extra use, bought data or moving fee here
        if getattr(contract, "charged_elsewhere", False) is True:
            return None
        line = last_line(db, tenant_id, contract.id)
        if line is None or not line.tax_category or line.price_includes_tax is None:
            return None
        terms = get_effective_account_terms(
            db,
            scope=TenantScope(tenant_id),
            account_id=contract.billing_account_id,
            at=datetime.now(UTC),
        )
        return Payer(
            billing_account_id=contract.billing_account_id,
            tax_category=line.tax_category,
            price_includes_tax=line.price_includes_tax,
            prepaid=terms.contract_type.value == "prepaid",
            customer_id=service.customer_id,
            since=getattr(contract, "usage_here_from", None),
            nobody_for=_nobody_for(db, tenant_id, contract),
        )


class UseOfService:
    """What a subscription's services have of use, told to subscriptions before
    their charging is handed to another system (D-1229)."""

    def _services(self, db: Session, tenant_id: UUID, contract_id: UUID) -> list[UUID]:
        return list(
            db.scalars(
                select(ServiceInstance.id)
                .where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.subscription_id == contract_id,
                )
                .order_by(ServiceInstance.id)
            )
        )

    def open(
        self, db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
    ) -> list[str]:
        return [
            said
            for service_id in self._services(db, tenant_id, contract_id)
            for said in unfinished(db, tenant_id, service_id, now)
        ]

    def read_here(
        self, db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
    ) -> list[tuple[bool, str]]:
        return [
            said
            for service_id in self._services(db, tenant_id, contract_id)
            if (said := read_this_month(db, tenant_id, service_id, now)) is not None
        ]

    def charged_up_to(
        self, db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
    ) -> date | None:
        found = [
            day
            for service_id in self._services(db, tenant_id, contract_id)
            if (day := charged_up_to(db, tenant_id, service_id, now)) is not None
        ]
        return max(found, default=None)


module = ModuleManifest(
    code="services_payers",
    version="0.1.0",
    joins=("services", "subscriptions", "billing", "usage_rating"),
    effects=("none",),
    contributions=(
        Contribution(PAYERS_POINT, Partner("services_payers", Payers())),
        Contribution(USE_OF_SERVICE_POINT, Partner("services_use", UseOfService())),
    ),
)

__all__ = ["Payers", "last_line", "module"]
