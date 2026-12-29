"""Signing, reading and withdrawing a customer's agreement (tenant plane).

Nobody reads signed agreements by default: staff need ``SEE``, withdrawing needs
``WITHDRAW``, the evidence also ``audit_history.read``. A customer sees what their own
login signed. The caller owns the transaction.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

# the step `withdraw` is declared there
from dotmac_commercial_agreements import signature_record  # noqa: F401
from dotmac_commercial_agreements.manifest import module
from dotmac_commercial_agreements.signature_models import (
    SEE,
    WITHDRAW,
    SignatureStatus,
    SignedAgreement,
    SignedAgreementEvidence,
)

EVIDENCE: Final = "audit_history.read"

Can = Callable[[str], bool]


class SignatureRefused(Exception):
    """Refused; the message says why."""


@dataclass(frozen=True, slots=True)
class Signed:
    """What may be shown: never the internet address or browser."""

    id: UUID
    customer_ref: str
    order_ref: str
    terms_ref: str
    text_shown: str
    text_sha256: str
    signer_name: str
    signer_email: str
    signed_at: datetime
    withdrawn_at: datetime | None


@dataclass(frozen=True, slots=True)
class Signing:
    customer_ref: str
    order_ref: str
    terms_ref: str
    #: The published terms as they are now.
    current_text: str
    #: The fingerprint the signing page was opened with.
    fingerprint_shown: str
    signer_name: str
    signer_email: str
    internet_address: str
    browser: str | None = None


def fingerprint_of_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def sign(
    db: Session,
    *,
    scope: TenantScope,
    signed_in_as: UUID | None,
    command: Signing,
    at: datetime | None = None,
) -> Signed:
    """Login, order and text are saved together or not at all. The order is the
    caller's to check: it must be one of this customer's."""
    if signed_in_as is None:
        raise SignatureRefused("sign in first")
    if not command.current_text.strip():
        raise SignatureRefused("there are no published terms")
    digest = fingerprint_of_text(command.current_text)
    if digest != command.fingerprint_shown:
        raise SignatureRefused("the terms changed; read the new text")
    for name in (
        "customer_ref",
        "order_ref",
        "terms_ref",
        "signer_name",
        "signer_email",
        "internet_address",
    ):
        if not str(getattr(command, name)).strip():
            raise SignatureRefused(f"{name} is missing")
    held = db.scalar(
        select(SignedAgreement.id).where(
            SignedAgreement.tenant_id == scope.tenant_id,
            SignedAgreement.order_ref == command.order_ref,
            SignedAgreement.withdrawn_at.is_(None),
        )
    )
    if held is not None:
        raise SignatureRefused("this order is already signed")
    row = SignedAgreement(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        customer_ref=command.customer_ref,
        signed_in_as=signed_in_as,
        order_ref=command.order_ref,
        terms_ref=command.terms_ref,
        text_shown=command.current_text,
        text_sha256=digest,
        signer_name=command.signer_name.strip(),
        signer_email=command.signer_email.strip(),
        signed_at=at or datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    db.add(
        SignedAgreementEvidence(
            agreement_id=row.id,
            tenant_id=scope.tenant_id,
            internet_address=command.internet_address,
            browser=command.browser,
        )
    )
    db.flush()
    return _signed(row)


def own(db: Session, *, scope: TenantScope, signed_in_as: UUID) -> list[Signed]:
    """The customer's own: what this login signed."""
    rows = db.scalars(
        select(SignedAgreement)
        .where(
            SignedAgreement.tenant_id == scope.tenant_id,
            SignedAgreement.signed_in_as == signed_in_as,
        )
        .order_by(SignedAgreement.signed_at)
    )
    return [_signed(row) for row in rows]


def read(db: Session, *, scope: TenantScope, can: Can, agreement_id: UUID) -> Signed:
    if not can(SEE):
        raise SignatureRefused("there is no such agreement")
    return _signed(_row(db, scope, agreement_id))


def evidence(
    db: Session, *, scope: TenantScope, can: Can, agreement_id: UUID
) -> tuple[str, str | None]:
    if not (can(SEE) and can(EVIDENCE)):
        raise SignatureRefused("there is no such agreement")
    row = db.get(SignedAgreementEvidence, agreement_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise SignatureRefused("there is no such agreement")
    return row.internet_address, row.browser


def withdraw(
    db: Session,
    *,
    scope: TenantScope,
    can: Can,
    actor: UUID,
    agreement_id: UUID,
    reason: str,
) -> Signed:
    """The text stays; the agreement stops counting."""
    if not can(WITHDRAW):
        raise SignatureRefused("there is no such agreement")
    if not reason.strip():
        raise SignatureRefused("give the reason")
    row: SignedAgreement = _row(db, scope, agreement_id)
    if row.withdrawn_at is not None:
        raise SignatureRefused("it is already withdrawn")
    with acting(db, module, SignedAgreement, "withdraw"):
        row.status = SignatureStatus.WITHDRAWN.value
        row.withdrawn_at = datetime.now(UTC)
        row.withdrawn_by, row.withdraw_reason = actor, reason.strip()
    return _signed(row)


def _row(db: Session, scope: TenantScope, agreement_id: UUID) -> SignedAgreement:
    row = db.get(SignedAgreement, agreement_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise SignatureRefused("there is no such agreement")
    return row


def _signed(row: SignedAgreement) -> Signed:
    return Signed(**{name: getattr(row, name) for name in Signed.__slots__})
