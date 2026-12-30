"""What keeps a billing account open here: a subscription that has not ended,
and one that ran and ended with days still to bill."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.statuses import ENDED


class _Running:
    def holds(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        contract = SubscriptionContract
        found = db.execute(
            select(contract.service_number, contract.description)
            .where(
                contract.tenant_id == tenant_id,
                contract.billing_account_id == billing_account_id,
                contract.status.not_in(ENDED),
            )
            .order_by(contract.id)
        )
        said = [
            f"subscription {number or words or ''} is running".replace("  ", " ")
            for number, words in found
        ]
        # ended, and its last days not billed: a closed account takes no charge
        owed = db.execute(
            select(contract.service_number, contract.description)
            .where(
                contract.tenant_id == tenant_id,
                contract.billing_account_id == billing_account_id,
                contract.status.in_(ENDED),
                contract.end_owed.is_(True),
                # one that waits to start and never did owes nothing
                or_(contract.count_rule.is_(None), contract.started_on.is_not(None)),
            )
            .order_by(contract.id)
        )
        said.extend(
            f"the last days of subscription {number or words or ''} are not billed"
            " yet: send the final bill".replace("  ", " ")
            for number, words in owed
        )
        return tuple(said)


RUNNING: Final = _Running()
