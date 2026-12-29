"""The rest of a long pass over an account's waiting charges.

One pass looks at so many charges and says where it stopped; the event it leaves
queues one of these tasks, which goes on from there in a save of its own. So
every waiting charge gets its turn, and one that doesn't fit holds up no other.
An owner's refusal of one charge is kept on it, and the pass goes on.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from pydantic import BaseModel
from sqlalchemy.orm import Session

from dotmac_money_flows.charging import charge_ports
from dotmac_money_flows.contracts import (
    AccountCreditChangedV1,
    AccountTermsChangedV1,
    FundedChargeCursorV1,
    FundedChargeStepFailed,
    SettledFundsV1,
)
from dotmac_money_flows.funded_charge import (
    on_account_credit_changed,
    on_settlement_settled,
    record_funded_charge_attention,
    reevaluate_account_terms,
)


class _From(BaseModel):
    billing_account_id: UUID
    after_created_at: datetime | None = None
    after_id: UUID | None = None

    def cursor(self) -> FundedChargeCursorV1 | None:
        if self.after_created_at is None or self.after_id is None:
            return None
        return FundedChargeCursorV1(self.after_created_at, self.after_id)


class AfterSettlementArgs(_From):
    settlement_id: UUID


class AfterTermsArgs(_From):
    at: datetime


class AfterCreditArgs(_From):
    pass


def _going_on(
    db: Session, tenant_id: UUID, run: Callable[[], Any], **again: Any
) -> None:
    """One page. A refused charge is set aside for a person, and the pass is
    asked for again from its start, so the ones behind it are not stranded."""
    try:
        with db.begin_nested():
            run()
    except FundedChargeStepFailed as error:
        record_funded_charge_attention(
            db,
            scope=TenantScope(tenant_id),
            code=error.code,
            ports=charge_ports(),
            instance_id=error.instance_id,
            **again,
        )


def after_settlement(db: Session, args: AfterSettlementArgs, context: Any) -> None:
    event = SettledFundsV1(args.billing_account_id, args.settlement_id, args.cursor())
    _going_on(
        db,
        context.tenant_id,
        lambda: on_settlement_settled(
            db,
            scope=TenantScope(context.tenant_id),
            event=event,
            ports=charge_ports(),
        ),
        funding_settlement_id=args.settlement_id,
    )


def after_terms(db: Session, args: AfterTermsArgs, context: Any) -> None:
    request = AccountTermsChangedV1(args.billing_account_id, args.at, args.cursor())
    _going_on(
        db,
        context.tenant_id,
        lambda: reevaluate_account_terms(
            db,
            scope=TenantScope(context.tenant_id),
            request=request,
            ports=charge_ports(),
        ),
    )


def after_credit(db: Session, args: AfterCreditArgs, context: Any) -> None:
    request = AccountCreditChangedV1(args.billing_account_id, args.cursor())
    _going_on(
        db,
        context.tenant_id,
        lambda: on_account_credit_changed(
            db,
            scope=TenantScope(context.tenant_id),
            request=request,
            ports=charge_ports(),
        ),
        continue_credit_recheck=True,
    )
