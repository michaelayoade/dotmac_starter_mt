"""Write off what a customer will not pay, and take that back.

A write-off is non-cash credit of the category ``write_off``, bound to one
invoice and applied in full: no money and no VAT moves, what is open becomes
nothing, and it is booked as cost under its own category. Taking it back is the
opposite entry: the application is reversed and the credit reduced to nothing,
so none is left to spend. A prepaid invoice has nothing open to write off.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency import fingerprint_of
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import models, service
from dotmac_billing.commands import (
    GrantNonCashCredit,
    ReduceNonCashCreditGrant,
    ReverseNonCashCreditApplication,
)
from dotmac_billing.contracts import (
    NonCashCreditClassificationV1,
    NonCashCreditPolicyParameterV1,
)
from dotmac_billing.errors import BillingRuleViolation

WRITE_OFF: Final = "write_off"
_OWNER: Final = "billing.write_off"

_CLASSIFICATION = NonCashCreditClassificationV1(
    WRITE_OFF,
    "billing",
    "billing:write_off",
    "1",
    fingerprint_of({"write_off": "1"}),
    (NonCashCreditPolicyParameterV1("route", "grant"),),
)


def write_off(
    db: Session,
    *,
    scope: TenantScope,
    invoice_id: UUID,
    occurred_at: datetime,
    source_ref: str,
    actor_ref: str,
) -> UUID:
    """Write off all that is open on a posted invoice. Returns the credit's id."""
    plane = service._models(scope)
    seen = service._one(db, scope=scope, model=plane.document, row_id=invoice_id)
    service._one(
        db,
        scope=scope,
        model=plane.account,
        row_id=seen.billing_account_id,
        lock=True,
    )

    def operation(session: Session) -> dict[str, object]:
        invoice = service._one(
            session, scope=scope, model=plane.document, row_id=invoice_id, lock=True
        )
        if service._is_prepaid(
            session,
            scope=scope,
            account_id=invoice.billing_account_id,
            at=occurred_at,
        ):
            raise BillingRuleViolation(
                "write_off_prepaid", "a prepaid customer owes nothing to write off"
            )
        open_amount = service._document_outstanding(
            session, scope=scope, document=invoice
        )
        if open_amount <= 0:
            raise BillingRuleViolation(
                "write_off_nothing_open", "nothing is open on this invoice"
            )
        grant = service.grant_non_cash_credit(
            session,
            scope=scope,
            command=GrantNonCashCredit(
                scope,
                invoice.billing_account_id,
                service._money(open_amount, invoice.currency, invoice.minor_units),
                _CLASSIFICATION,
                source_ref,
                _OWNER,
                source_ref,
                "1",
                actor_ref,
                source_ref,
                occurred_at,
                restricted_document_id=invoice.id,
                apply_on_issue=True,
            ),
        )
        return {"grant_id": str(grant.grant_id)}

    outcome = service._idempotent(
        db,
        scope=scope,
        operation_scope=_OWNER,
        key=source_ref,
        fingerprint=fingerprint_of({"invoice_id": invoice_id}),
        operation=operation,
    )
    return UUID(str(outcome.result["grant_id"]))


def take_write_off_back(
    db: Session,
    *,
    scope: TenantScope,
    grant_id: UUID,
    occurred_at: datetime,
    source_ref: str,
    actor_ref: str,
) -> UUID:
    """Make the written-off amount owed again. Returns the reversing effect's id."""
    plane = service._models(scope)
    grant = service._one(db, scope=scope, model=plane.non_cash_grant, row_id=grant_id)
    service._one(
        db,
        scope=scope,
        model=plane.account,
        row_id=grant.billing_account_id,
        lock=True,
    )
    if grant.category != WRITE_OFF:
        raise BillingRuleViolation("not_a_write_off", "this is not a write-off")

    def operation(session: Session) -> dict[str, object]:
        effect = models.NonCashCreditEffect
        applied = session.scalar(
            select(effect.id).where(
                effect.tenant_id == scope.tenant_id,
                effect.grant_id == grant_id,
                effect.effect_kind == "application",
            )
        )
        if applied is None:
            raise BillingRuleViolation("not_a_write_off", "nothing was written off")
        reversed_ = service.reverse_non_cash_credit_application(
            session,
            scope=scope,
            command=ReverseNonCashCreditApplication(
                scope,
                applied,
                source_ref,
                _OWNER,
                source_ref,
                "1",
                actor_ref,
                source_ref,
                occurred_at,
            ),
        )
        reduced = f"{source_ref}:reduce"
        service.reduce_non_cash_credit_grant(
            session,
            scope=scope,
            command=ReduceNonCashCreditGrant(
                scope,
                grant_id,
                reduced,
                _OWNER,
                reduced,
                "1",
                actor_ref,
                source_ref,
                occurred_at,
            ),
        )
        return {"effect_id": str(reversed_.effect_id)}

    outcome = service._idempotent(
        db,
        scope=scope,
        operation_scope=f"{_OWNER}.take_back",
        key=source_ref,
        fingerprint=fingerprint_of({"grant_id": grant_id}),
        operation=operation,
    )
    return UUID(str(outcome.result["effect_id"]))


def refuse_write_off(db: Session, tenant_id: UUID, grant_id: UUID) -> None:
    """A write-off is changed by its own commands only, never as goodwill."""
    grant = models.NonCashCreditGrant
    category = db.scalar(
        select(grant.category).where(grant.tenant_id == tenant_id, grant.id == grant_id)
    )
    if category == WRITE_OFF:
        raise BillingRuleViolation(
            "write_off_not_goodwill", "a write-off is taken back by its own action"
        )
