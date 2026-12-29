"""What keeps a billing account open here: a charge still waiting, and used days
of a refunded period that are not billed."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_billing import get_paid_time_changes
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows.charging import charge_state, used_days_key
from dotmac_money_flows.contracts import FundedChargeState
from dotmac_money_flows.invoice_setup import WaitingCharge, WaitingStatus
from dotmac_money_flows.models import FundedChargeInstance

_UNDONE = (
    FundedChargeState.PENDING.value,
    FundedChargeState.ATTENTION_REQUIRED.value,
)


class _Waiting:
    def holds(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        said = []
        charge = FundedChargeInstance
        if db.scalar(
            select(charge.id)
            .where(
                charge.tenant_id == tenant_id,
                charge.billing_account_id == billing_account_id,
                charge.state.in_(_UNDONE),
            )
            .limit(1)
        ):
            said.append("a charge is waiting for money or for a look")
        waiting = WaitingCharge
        for status, why in (
            (WaitingStatus.waiting, "a charge is waiting for its invoice"),
            (WaitingStatus.never, "a charge can't be charged: try again or stop it"),
        ):
            if db.scalar(
                select(waiting.id)
                .where(
                    waiting.tenant_id == tenant_id,
                    waiting.billing_account_id == billing_account_id,
                    waiting.status == status,
                )
                .limit(1)
            ):
                said.append(why)
        if any(
            charge_state(db, tenant_id, used_days_key(change.change_id)) is None
            for change in get_paid_time_changes(
                db,
                tenant_id,
                billing_account_id=billing_account_id,
                unpaid_only=True,
            )
        ):
            said.append("used days of a refunded period are not billed yet")
        return tuple(said)


HOLDS: Final = _Waiting()
