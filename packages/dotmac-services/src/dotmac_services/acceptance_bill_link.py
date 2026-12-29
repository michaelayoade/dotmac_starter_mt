"""Customer care reads whether the subscription is active and its first bill
paid. Runs exactly when services and subscriptions both run. Only reads."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_subscriptions.charged.charges import line_state
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.acceptance import BEFORE_ACCEPTANCE_POINT


def _first_bill(db: Session, tenant_id: UUID, contract_id: UUID) -> str:
    """The first charge asked of each line of the contract."""
    contract = db.get(SubscriptionContract, contract_id)
    if contract is None or contract.tenant_id != tenant_id:
        return "not known"
    if contract.charged_elsewhere:
        return "charged elsewhere"
    lines = (
        select(SubscriptionContractLine.contract_line_key)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
    )
    first: dict[UUID, SubscriptionLineCharge] = {}
    for row in db.scalars(
        select(SubscriptionLineCharge)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key.in_(lines),
        )
        .order_by(SubscriptionLineCharge.number)
    ):
        first.setdefault(row.contract_line_key, row)
    if not first:
        return "not billed yet"
    states = [line_state(db, tenant_id, row) for row in first.values()]
    paid = all(state is not None and state.state == "paid" for state in states)
    return "paid" if paid else "not paid yet"


class _Bills:
    def lines(
        self, db: Session, tenant_id: UUID, service_id: UUID, refs: tuple[str, ...]
    ) -> list[tuple[str, str]]:
        found = []
        for ref in refs:
            contract = db.get(SubscriptionContract, UUID(ref))
            if contract is None or contract.tenant_id != tenant_id:
                continue
            active = str(contract.status) == "active"
            found.append(("Subscription", "active" if active else "not active"))
            found.append(("First bill", _first_bill(db, tenant_id, contract.id)))
        return found


module = ModuleManifest(
    code="services_acceptance_bills",
    version="0.1.0",
    joins=("services", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(
            BEFORE_ACCEPTANCE_POINT, Partner("services.before_bill", _Bills())
        ),
    ),
)

__all__ = ["module"]
