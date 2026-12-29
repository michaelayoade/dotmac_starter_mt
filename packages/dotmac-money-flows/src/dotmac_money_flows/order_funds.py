"""An order's own money pays the order's own charges (D-573).

Money set aside for an order is free for nothing else. When a charge of one of
its lines gets its invoice, that much is freed and pays it, in the same save.
What no line waits for any more becomes free money on the account; paying it
out stays a person's decision. Billing does the freeing, asked here: this module
says whose money it is and whether it may be freed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_billing import (
    BillingPorts,
    CorrectSettlementEarmarkV1,
    EarmarkCorrectionVerificationRequestV1,
    EarmarkCorrectionVerificationV1,
    PassOnEarmarkV1,
    ReleaseEarmarkV1,
    SetAsideV1,
    free_money,
    released_under,
    set_aside_for_target,
)
from dotmac_durable_timers import enqueue_task
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_money_flows._billing_road import run_billing
from dotmac_money_flows._order_hold import SOURCE
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.order_port import draws_no_more, order_of_line, shares_of

RELEASE_TASK: Final = "money_flows:release_order_money"
#: Of ``pass_on``: what a payment holds beyond what its order lacked.
EXCESS: Final = "excess"
_ORDER: Final = "order"


def _claims(
    db: Session, scope: TenantScope, order_id: UUID, account_id: UUID | None = None
) -> tuple[SetAsideV1, ...]:
    return set_aside_for_target(
        db,
        scope=scope,
        source_system=SOURCE,
        source_kind=_ORDER,
        source_fact_id=str(order_id),
        billing_account_id=account_id,
    )


def _order_of(db: Session, scope: TenantScope, sale_line: UUID | None) -> UUID | None:
    return None if sale_line is None else order_of_line(db, scope.tenant_id, sale_line)


def own_money(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    sale_line: UUID | None,
    had: Mapping[UUID, Decimal] | None = None,
) -> Decimal:
    """What the charge of this sold line may take out of what is set aside for
    its order, on this account: the line's share. That is never more than its
    price, less what it has had; and not what is kept for a service line still
    to be billed, unless it is that line. ``had``: what each line was already
    counted by a reckoning over several charges; it is gone from that line's
    rest and from what the order holds (D-980)."""
    found = order_held(db, scope, account_id, sale_line)
    if found is None:
        return Decimal(0)
    order_id, held = found
    counted = had or {}
    mine, kept = Decimal(0), Decimal(0)
    lines = shares_of(db, scope.tenant_id, order_id)
    service = any(one.line_id == sale_line and one.kept for one in lines)
    for one in lines:
        gone = counted.get(one.line_id, Decimal(0))
        held -= gone
        left = one.price - _had(db, scope, order_id, one.line_id) - gone
        left = max(left, Decimal(0))
        if one.line_id == sale_line:
            mine = left
        elif one.kept and not service:
            kept += left
    return min(mine, max(held - kept, Decimal(0)))


def _had(db: Session, scope: TenantScope, order_id: UUID, line_id: UUID) -> Decimal:
    """What a line's charges have taken of the order's money."""
    freed = released_under(db, scope, f"order:{order_id}:draw:{line_id}:")
    return sum((amount for _, amount in freed), Decimal(0))


def drawn_onto(db: Session, scope: TenantScope, order_id: UUID) -> dict[UUID, Decimal]:
    """Invoice -> what of the order's money was freed to pay it. Money freed for
    a charge that has no invoice yet is left out."""
    start = f"order:{order_id}:draw:"
    found: dict[UUID, Decimal] = {}
    for ref, amount in released_under(db, scope, start):
        # line : i<invoice> or c<funded charge> : which try : claim
        tag = ref.removeprefix(start).split(":")[1]
        invoice: UUID | None = UUID(tag[1:])
        if tag[0] == "c":
            invoice = db.scalar(
                select(FundedChargeInstance.document_id).where(
                    FundedChargeInstance.tenant_id == scope.tenant_id,
                    FundedChargeInstance.id == invoice,
                )
            )
        if invoice is not None:
            found[invoice] = found.get(invoice, Decimal(0)) + amount
    return found


def order_held(
    db: Session, scope: TenantScope, account_id: UUID, sale_line: UUID | None
) -> tuple[UUID, Decimal] | None:
    """The order of this sold line and what it holds on this account; lines of
    one order share it."""
    order_id = _order_of(db, scope, sale_line)
    if order_id is None:
        return None
    held = sum(
        (one.held.amount for one in _claims(db, scope, order_id, account_id)),
        Decimal(0),
    )
    return order_id, held


def money_for(
    db: Session, scope: TenantScope, account_id: UUID, sale_line: UUID | None
) -> Decimal:
    """What a charge may be paid from: free money, and its own order's."""
    own = own_money(db, scope, account_id, sale_line)
    return free_money(db, scope=scope, account_id=account_id) + own


class _Owner:
    """The owner of an order's money says it may be freed: only money set aside
    for that order alone, and only while ``still`` holds."""

    def __init__(self, order_id: UUID, still: Callable[[], bool]) -> None:
        self._order = (SOURCE, _ORDER, str(order_id))
        self._still = still

    def verify_correction(
        self, request: EarmarkCorrectionVerificationRequestV1
    ) -> EarmarkCorrectionVerificationV1 | None:
        command: CorrectSettlementEarmarkV1 = request.command
        if type(command.change) is not ReleaseEarmarkV1 or not all(
            claim.targets
            and all(
                (t.source_system, t.source_kind, t.source_fact_id) == self._order
                for t in claim.targets
            )
            for claim in request.claims
        ):
            return None
        if not self._still():
            return None
        return EarmarkCorrectionVerificationV1(
            request.operation,
            request.command_digest,
            tuple((c.earmark_id, c.evidence_fingerprint) for c in request.claims),
            f"money_flows.order_funds:{self._order[2]}",
            f"money_flows.order_funds:{command.change.source_ref}",
        )


def pass_on(
    db: Session,
    scope: TenantScope,
    order_id: UUID,
    earmark_id: UUID,
    amount: Money,
    *,
    ref: str,
    still: Callable[[], bool] = lambda: True,
    right: str | None = None,
) -> None:
    """Free ``amount`` of one claim of the order. ``right``: of the press that
    does this, so that the person needs no further one."""
    at = db.scalar(select(func.now()))
    run_billing(
        db,
        scope,
        "billing.earmark.pass_on",
        PassOnEarmarkV1(
            scope=scope,
            earmark_id=earmark_id,
            amount=amount,
            source_system=SOURCE,
            source_kind=_ORDER,
            source_fact_id=str(order_id),
            source_ref=f"order:{order_id}:{ref}:{earmark_id}",
            occurred_at=at,
        ),
        key=f"order:{order_id}:{ref}:{earmark_id}",
        at=at,
        ports=BillingPorts(earmark_verifier=_Owner(order_id, still)),
        right=right,
    )


def draw(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    sale_line: UUID | None,
    most: Money,
    *,
    onto: str,
    attempt: str = "new",
) -> Money | None:
    """In the save that makes the invoice of a sold line: free up to ``most`` of
    the line's share of its order's money, oldest first, to pay it. What was
    freed; None: nothing. ``onto``: ``i`` and the invoice, or ``c`` and the
    funded charge it is for. ``attempt`` keeps two draws of one charge apart."""
    order_id = _order_of(db, scope, sale_line)
    if order_id is None:
        return None
    share = min(most.amount, own_money(db, scope, account_id, sale_line))
    left = share
    ref = f"draw:{sale_line}:{onto}:{attempt}"
    for claim in _claims(db, scope, order_id, account_id):
        take = min(left, claim.held.amount)
        if take <= 0:
            continue
        pass_on(
            db,
            scope,
            order_id,
            claim.earmark_id,
            Money.of(take, claim.held.currency),
            ref=ref,
            # whoever got this far has just billed the line
            right="billing.invoice.issue",
        )
        left -= take
    taken = share - left
    if taken <= 0:
        return None
    queue_release(db, scope.tenant_id, order_id, ref)
    return Money.of(taken, most.currency)


class ReleaseOrderMoneyArgs(BaseModel):
    order_id: UUID


def queue_release(db: Session, tenant_id: UUID, order_id: UUID, ref: str) -> None:
    """Looked at after this save, by the job, which needs no person's right."""
    enqueue_task(
        db,
        tenant_id=tenant_id,
        task=RELEASE_TASK,
        args=ReleaseOrderMoneyArgs(order_id=order_id),
        dedupe_key=f"money_flows.release_order_money:{order_id}:{ref}",
    )


def release_order_money(db: Session, args: ReleaseOrderMoneyArgs, context: Any) -> None:
    """The order is cancelled, or no line of it waits for a bill any more: what
    is still set aside for it becomes free money on the account."""
    tenant_id = context.tenant_id
    # the order is locked first, then billing locks the account
    if not draws_no_more(db, tenant_id, args.order_id):
        return
    scope = TenantScope(tenant_id)
    for claim in _claims(db, scope, args.order_id):
        pass_on(
            db,
            scope,
            args.order_id,
            claim.earmark_id,
            claim.held,
            ref=f"rest:{claim.held.amount}",
            still=lambda: draws_no_more(db, tenant_id, args.order_id),
        )


__all__ = [
    "EXCESS",
    "RELEASE_TASK",
    "ReleaseOrderMoneyArgs",
    "draw",
    "drawn_onto",
    "money_for",
    "order_held",
    "own_money",
    "pass_on",
    "queue_release",
    "release_order_money",
]
