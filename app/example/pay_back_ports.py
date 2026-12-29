"""Paying credit back, for the example company: banking's bank file pays the
requests and keeps each paid once; the integrator says whose account a number
is; billing names the holder and writes to them, and shows the account button."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from dotmac_banking import claim_by_hand, payment_standing, release_by_hand
from dotmac_banking.paying import (
    PAYMENT_SOURCES,
    NotReadyV1,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
)
from dotmac_billing import PAY_BACK, holder_name, tell_holder
from dotmac_integration import checks
from dotmac_kernel.commands import Command
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_money_flows import pay_back
from sqlalchemy.orm import Session

_CHECK = "bank.account.check.v1"
_KIND = "money_flows.credit_pay_back"
_STATUS = {
    checks.FITS: "fits",
    checks.DIFFERS: "differs",
    checks.NOT_FOUND: "not_found",
}


class _Bank:
    def standing(
        self, db: Session, tenant_id: UUID, kind: str, source_id: UUID
    ) -> str | None:
        return payment_standing(db, tenant_id, kind, source_id)

    def claim(
        self, ctx: ListContext, kind: str, source_id: UUID, reference: str
    ) -> None:
        try:
            claim_by_hand(ctx, kind, source_id, reference)
        except ConflictError:
            raise pay_back.PayBackTaken from None

    def release(self, ctx: ListContext, kind: str, source_id: UUID, why: str) -> None:
        release_by_hand(ctx, kind, source_id, why)


class _Names:
    def ask(
        self,
        db: Session,
        tenant_id: UUID,
        subject: tuple[str, str, str],
        number: str,
        bank_code: str,
        expected_name: str,
        asked_by: UUID,
    ) -> None:
        try:
            checks.ask(
                db,
                tenant_id=tenant_id,
                capability_id=_CHECK,
                subject=checks.Subject(*subject),
                number=number,
                bank_code=bank_code,
                expected_name=expected_name,
                asked_by=asked_by,
            )
        except checks.CheckRefused:
            raise pay_back.NameCheckRefused from None

    def of(
        self,
        db: Session,
        tenant_id: UUID,
        subject: tuple[str, str, str],
        number: str,
        bank_code: str,
    ) -> pay_back.NameAnswer | None:
        found = checks.check_of(
            db,
            tenant_id=tenant_id,
            capability_id=_CHECK,
            subject=checks.Subject(*subject),
            number=number,
            bank_code=bank_code,
        )
        if found is None:
            return None
        return pay_back.NameAnswer(
            found.id,
            _STATUS.get(found.status, "waiting"),
            found.confirmed_at is not None,
        )

    def confirm(
        self, db: Session, tenant_id: UUID, check_id: UUID, actor_party_id: UUID
    ) -> None:
        try:
            checks.confirm(
                db,
                tenant_id=tenant_id,
                check_id=check_id,
                actor_party_id=actor_party_id,
            )
        except checks.CheckRefused:
            raise pay_back.NameCheckRefused from None


class _Holders:
    """Billing's customer papers know the holder and write to them."""

    def name_of(self, db: Session, tenant_id: UUID, customer_id: UUID) -> str | None:
        return holder_name(db, tenant_id, customer_id)

    def tell(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        what: str,
        values: dict[str, str],
        key: str,
        account_id: UUID,
    ) -> None:
        tell_holder(
            db,
            tenant_id,
            customer_id,
            what,
            values=values,
            key=key,
            account_id=account_id,
        )


def _read(
    db: Session, tenant_id: UUID, source_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    found = pay_back.to_pay(db, tenant_id, source_id)
    if found is None:
        return None
    if isinstance(found, str):
        return NotReadyV1(found)
    return ReadyToPayV1(
        source_kind=_KIND,
        source_id=found.source_id,
        payee_ref=f"customer:{found.customer_id}",
        payee_name=found.payee_name,
        bank_code=found.bank_code,
        account_row=found.account_row,
        account_column=found.account_column,
        check_subject=found.check_subject,
        amount=found.amount,
        reference=found.reference,
        due_on=found.due_on,
    )


def _paid(ctx: Any, done: PaidByBankV1) -> Sequence[tuple[Command, Any]]:
    return pay_back.sent_by_bank(
        ctx,
        done.source_id,
        day_sent=done.day,
        reference_=done.reference,
        cash_ref=done.cash_account_ref,
        line_key=done.key.value,
    )


module = ModuleManifest(
    code="example_pay_back",
    version="0.1.0a1",
    core=False,
    dependencies=("banking", "money_flows"),
    works_with=("integration",),
    contributions=(
        Contribution(
            PAYMENT_SOURCES,
            PaymentSource(
                source_kind=_KIND,
                right="billing.pay_back.paid",
                waiting=pay_back.waiting_to_pay,
                read=_read,
                paid=_paid,
                lock_first=pay_back.lock_before_the_bank,
            ),
        ),
    ),
)


def install() -> None:
    pay_back.bind_pay_back(_Bank(), _Names(), _Holders())
    PAY_BACK[:] = [pay_back.BUTTON]


__all__ = ["install", "module"]
