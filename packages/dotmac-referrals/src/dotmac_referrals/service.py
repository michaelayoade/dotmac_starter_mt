"""The single writer for referral programme and attribution lifecycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_referrals.contracts import (
    CaptureReferral,
    CaptureReferralV2,
    ContractError,
    CreateProgramme,
    IssueCode,
    RecordConversion,
    fingerprint,
)
from dotmac_referrals.models import (
    Referral,
    ReferralCode,
    ReferralConversion,
    ReferralProgramme,
    ReferralProgrammeVersion,
    ReferralStatus,
    RewardState,
)
from dotmac_referrals.settings import (
    REWARD_AMOUNT,
    REWARD_AUTO,
    REWARD_CURRENCY,
    WINDOW_DAYS,
)

REWARD_REQUESTED_EVENT = "referrals.reward.requested.v1"


class ReferralError(ValueError):
    """A referral command cannot be admitted."""


class RefusedRule(BadRequestError, ReferralError):
    """What was given can't be, in words for the person."""


class NotFound(ReferralError):
    """A tenant-local referral subject does not exist."""


class Conflict(ReferralError):
    """A stable referral identity is already used differently."""


class Refused(ConflictError, Conflict):
    """The state of a referral doesn't allow it, in words for the person."""


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContractError(f"{name} must be timezone-aware")


def _instant(value: datetime) -> datetime:
    """Normalize SQLite's timezone-erasing round trip for comparisons."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def create_programme(
    db: Session,
    *,
    scope: TenantScope,
    command: CreateProgramme,
    recorded_at: datetime,
) -> ReferralProgramme:
    _aware("recorded_at", recorded_at)
    existing = db.scalar(
        select(ReferralProgramme).where(
            ReferralProgramme.tenant_id == scope.tenant_id,
            ReferralProgramme.code == command.code,
        )
    )
    if existing is not None:
        raise Refused(f"referral programme code {command.code} already exists")
    programme = ReferralProgramme(
        tenant_id=scope.tenant_id,
        code=command.code,
        name=command.name,
        qualification_policy_ref=command.qualification_policy_ref,
        reward_policy_ref=command.reward_policy_ref,
        status="active",
        created_at=recorded_at,
        updated_at=recorded_at,
    )
    db.add(programme)
    db.flush()
    version = ReferralProgrammeVersion(
        tenant_id=scope.tenant_id,
        programme_id=programme.id,
        version_number=1,
        qualification_policy_ref=command.qualification_policy_ref,
        reward_policy_ref=command.reward_policy_ref,
        content_digest=fingerprint(
            {
                "programme_code": command.code,
                "qualification_policy_ref": command.qualification_policy_ref,
                "reward_policy_ref": command.reward_policy_ref,
            }
        ),
        frozen_at=recorded_at,
    )
    db.add(version)
    db.flush()
    programme.active_version_id = version.id
    db.flush()
    return programme


def issue_code(
    db: Session,
    *,
    scope: TenantScope,
    command: IssueCode,
    recorded_at: datetime,
) -> ReferralCode:
    _aware("recorded_at", recorded_at)
    if command.expires_at <= recorded_at:
        raise RefusedRule("a referral code must expire after it is issued")
    programme = db.scalar(
        select(ReferralProgramme).where(
            ReferralProgramme.tenant_id == scope.tenant_id,
            ReferralProgramme.id == command.programme_id,
        )
    )
    if programme is None or programme.status != "active":
        raise NotFound("active referral programme was not found")
    existing = db.scalar(
        select(ReferralCode).where(
            ReferralCode.tenant_id == scope.tenant_id,
            ReferralCode.code == command.code,
        )
    )
    if existing is not None:
        if (
            existing.programme_id == command.programme_id
            and existing.referrer_ref == command.referrer_ref
            and existing.expires_at == command.expires_at
        ):
            return existing
        raise Refused(
            f"referral code {command.code} already identifies another invitation"
        )
    row = ReferralCode(
        tenant_id=scope.tenant_id,
        programme_id=programme.id,
        referrer_ref=command.referrer_ref,
        code=command.code,
        status="active",
        expires_at=command.expires_at,
        issued_at=recorded_at,
    )
    db.add(row)
    db.flush()
    return row


def capture_referral(
    db: Session,
    *,
    scope: TenantScope,
    command: CaptureReferral,
    recorded_at: datetime,
) -> Referral:
    return _capture(
        db,
        scope=scope,
        command=command,
        service_location_ref=None,
        check_location=False,
        recorded_at=recorded_at,
    )


def capture_referral_v2(
    db: Session,
    *,
    scope: TenantScope,
    command: CaptureReferralV2,
    recorded_at: datetime,
) -> Referral:
    """Capture a referral, optionally naming the opaque place it would serve.

    Behaves as V1 and additionally stores the opaque `service_location_ref`.
    A replay of the same source event must carry the same location: a different
    one is a conflict rather than a silent overwrite.
    """
    return _capture(
        db,
        scope=scope,
        command=command,
        service_location_ref=command.service_location_ref,
        check_location=True,
        recorded_at=recorded_at,
    )


def _capture(
    db: Session,
    *,
    scope: TenantScope,
    command: CaptureReferral | CaptureReferralV2,
    service_location_ref: str | None,
    check_location: bool,
    recorded_at: datetime,
) -> Referral:
    _aware("recorded_at", recorded_at)
    existing = db.scalar(
        select(Referral).where(
            Referral.tenant_id == scope.tenant_id,
            Referral.source_owner == command.source_owner,
            Referral.source_event_id == command.source_event_id,
        )
    )
    if existing is not None:
        if existing.source_fingerprint != command.source_fingerprint:
            raise Conflict(
                "fault: a source event was replayed with different referral content"
            )
        if check_location and existing.service_location_ref != service_location_ref:
            raise Conflict(
                "fault: a source event was replayed with a different location"
            )
        return existing
    invitation = db.scalar(
        select(ReferralCode).where(
            ReferralCode.tenant_id == scope.tenant_id,
            ReferralCode.code == command.code,
        )
    )
    if (
        invitation is None
        or invitation.status != "active"
        or _instant(invitation.expires_at) <= _instant(recorded_at)
    ):
        raise NotFound("active referral code was not found")
    row = Referral(
        tenant_id=scope.tenant_id,
        programme_id=invitation.programme_id,
        code_id=invitation.id,
        referred_subject_ref=command.referred_subject_ref,
        source_owner=command.source_owner,
        source_event_id=command.source_event_id,
        source_fingerprint=command.source_fingerprint,
        service_location_ref=service_location_ref,
        status=ReferralStatus.WAITING,
        attributed_at=recorded_at,
    )
    db.add(row)
    db.flush()
    return row


def record_conversion(
    db: Session,
    *,
    scope: TenantScope,
    command: RecordConversion,
    recorded_at: datetime,
) -> ReferralConversion:
    _aware("recorded_at", recorded_at)
    existing = db.scalar(
        select(ReferralConversion).where(
            ReferralConversion.tenant_id == scope.tenant_id,
            ReferralConversion.referral_id == command.referral_id,
        )
    )
    if existing is not None:
        if (
            existing.conversion_ref != command.conversion_ref
            or existing.qualification_evidence_digest
            != command.qualification_evidence_digest
        ):
            raise Conflict(
                "fault: a referral conversion was replayed with different evidence"
            )
        return existing
    referral = db.scalar(
        select(Referral).where(
            Referral.tenant_id == scope.tenant_id,
            Referral.id == command.referral_id,
        )
    )
    if referral is None:
        raise NotFound("referral was not found")
    programme = db.scalar(
        select(ReferralProgramme).where(
            ReferralProgramme.tenant_id == scope.tenant_id,
            ReferralProgramme.id == referral.programme_id,
        )
    )
    if programme is None:
        raise NotFound("referral programme was not found")
    if referral.status not in (ReferralStatus.WAITING, ReferralStatus.EXPIRED):
        raise Refused("only a waiting or expired referral can qualify")
    reward_request_ref = f"reward:{uuid4()}"
    placeholder_outbox_id = uuid4()
    conversion = ReferralConversion(
        tenant_id=scope.tenant_id,
        referral_id=referral.id,
        conversion_ref=command.conversion_ref,
        qualification_evidence_digest=command.qualification_evidence_digest,
        reward_request_ref=reward_request_ref,
        outbox_event_id=placeholder_outbox_id,
        converted_at=recorded_at,
    )
    db.add(conversion)
    db.flush()
    event = enqueue_event(
        db,
        tenant_id=scope.tenant_id,
        event_type=REWARD_REQUESTED_EVENT,
        correlation_id=str(conversion.id),
        payload={
            "contract": REWARD_REQUESTED_EVENT,
            "referral_id": str(referral.id),
            "referrer_ref": db.scalar(
                select(ReferralCode.referrer_ref).where(
                    ReferralCode.tenant_id == scope.tenant_id,
                    ReferralCode.id == referral.code_id,
                )
            ),
            "conversion_ref": conversion.conversion_ref,
            "reward_request_ref": reward_request_ref,
            "reward_policy_ref": programme.reward_policy_ref,
            "qualification_evidence_digest": command.qualification_evidence_digest,
        },
    )
    conversion.outbox_event_id = event.id
    referral.status = ReferralStatus.QUALIFIED
    referral.qualified_at = recorded_at
    amount = resolve(db, REWARD_AMOUNT, tenant_id=scope.tenant_id)
    if amount and amount > 0:
        referral.reward_amount = amount
        referral.reward_currency = resolve(
            db, REWARD_CURRENCY, tenant_id=scope.tenant_id
        )
        referral.reward_state = (
            RewardState.APPROVED
            if resolve(db, REWARD_AUTO, tenant_id=scope.tenant_id)
            else RewardState.WAITING
        )
    db.flush()
    return conversion


def reject_referral(
    db: Session, *, scope: TenantScope, referral_id: UUID, reason: str
) -> Referral:
    """Not possible once the reward is given; an open reward is cancelled."""
    if not reason.strip():
        raise RefusedRule("give the reason")
    referral = _referral(db, scope, referral_id)
    if referral.status in (ReferralStatus.REWARDED, ReferralStatus.REJECTED):
        raise Refused("this referral can no longer be rejected")
    referral.status = ReferralStatus.REJECTED
    referral.reject_reason = reason.strip()[:500]
    if referral.reward_state != RewardState.NONE:
        referral.reward_state = RewardState.CANCELLED
    db.flush()
    return referral


def expire_referrals(db: Session, *, scope: TenantScope, at: datetime) -> int:
    """Waiting referrals whose days are over."""
    _aware("at", at)
    days = resolve(db, WINDOW_DAYS, tenant_id=scope.tenant_id)
    rows = db.scalars(
        select(Referral).where(
            Referral.tenant_id == scope.tenant_id,
            Referral.status == ReferralStatus.WAITING,
            Referral.attributed_at < at - timedelta(days=days),
        )
    ).all()
    for row in rows:
        row.status = ReferralStatus.EXPIRED
    db.flush()
    return len(rows)


def _referral(db: Session, scope: TenantScope, referral_id: UUID) -> Referral:
    row = db.get(Referral, referral_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise NotFound("referral was not found")
    return row


__all__ = [
    "Conflict",
    "NotFound",
    "REWARD_REQUESTED_EVENT",
    "ReferralError",
    "capture_referral",
    "capture_referral_v2",
    "create_programme",
    "expire_referrals",
    "issue_code",
    "record_conversion",
    "reject_referral",
]
