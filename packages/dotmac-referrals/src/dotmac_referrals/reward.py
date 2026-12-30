"""Giving a referral's reward: money off the referrer's later invoices.

Referrals decides whether; who credits it is the link with billing
(``billing_link``). Without that link the reward is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_referrals.models import (
    Referral,
    ReferralCode,
    ReferralStatus,
    RewardState,
)
from dotmac_referrals.settings import REWARD_LIMIT

REWARDS_POINT: Final = "referrals.rewards"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"referrals.reward.{code}", english)


NO_CREDIT: Final = LocalizedText(
    "referrals.no_credit", "Billing cannot credit a referral reward yet"
)
NONE_SET: Final = _word("none_set", "No reward is set for this referral")
NOT_APPROVED: Final = _word("not_approved", "The reward is not approved yet")
NOT_PAID: Final = _word(
    "not_paid", "The new customer has not paid since being referred"
)
NO_ACCOUNT: Final = _word(
    "no_account", "The referrer needs one billing account in the reward's currency"
)
CHOOSE: Final = _word(
    "choose", "The referrer has several billing accounts: choose which to credit"
)
SAME_PERSON: Final = _word("same_person", "Nobody is rewarded for bringing themselves")
OVER_LIMIT: Final = _word("over_limit", "This is over what one referrer is given")
NOT_ALLOWED: Final = _word("not_allowed", "You may not give credit")
PREPAID: Final = _word("prepaid", "A prepaid account cannot yet be given a reward")
TAKEN_BACK: Final = _word("taken_back", "This reward was taken back")
NOT_GIVEN: Final = _word("not_given", "No reward has been given")
NOT_FOUND: Final = _word("not_found", "The credit of this reward was not found")
USED: Final = _word(
    "used",
    "Part of this reward is already used on an invoice. A person decides what "
    "happens to it; nothing was changed",
)
NOT_ALLOWED_BACK: Final = _word("not_allowed_back", "You may not take credit back")
NOT_TAKEN: Final = _word(
    "not_taken", "The credit could not be taken back; nothing was changed"
)
WORDS: Final = (
    NO_CREDIT,
    NONE_SET,
    NOT_APPROVED,
    NOT_PAID,
    NO_ACCOUNT,
    CHOOSE,
    OVER_LIMIT,
    NOT_ALLOWED,
    PREPAID,
    TAKEN_BACK,
    NOT_GIVEN,
    NOT_FOUND,
    USED,
    NOT_ALLOWED_BACK,
    NOT_TAKEN,
)


class Rewards(Protocol):
    def of_person(self, db: Any, tenant_id: UUID, party_ref: str) -> tuple[str, ...]:
        """Every reference of one person, records put together included."""

    def choices(
        self, ctx: ListContext, referrer_ref: str, currency: str
    ) -> list[tuple[str, str]]:
        """``(reference, label)`` of the accounts to choose from, where several."""

    def has_paid(self, ctx: ListContext, party_ref: str, since: datetime) -> bool:
        """Their own money, received from ``since`` on, that still stands."""

    def locks(
        self, db: Any, tenant_id: UUID, referrer_ref: str, currency: str
    ) -> Mapping[type, list[UUID]]:
        """What billing writes to, locked with the referral."""

    def give(
        self,
        ctx: ListContext,
        *,
        referral_id: UUID,
        referrer_ref: str,
        amount: Decimal,
        currency: str,
        reason: str,
        key: Any,
        chosen: str = "",
    ) -> None:
        """Credit once per referral, by billing's own command."""

    def take_back(
        self, ctx: ListContext, *, referral_id: UUID, reason: str, key: Any
    ) -> None:
        """Reduce the credit by all of it, or refuse where any is used."""

    def credit_locks(
        self, db: Any, tenant_id: UUID, referral_id: UUID
    ) -> Mapping[type, list[UUID]]:
        """What taking the credit back writes to."""


def rewards() -> Rewards:
    try:
        found = active_contributions(REWARDS_POINT)
    except ContributionError:
        found = ()
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    raise ActionRefused(NO_CREDIT)


def accounts_to_credit(ctx: ListContext, record_id: UUID) -> list[tuple[str, str]]:
    row = ctx.db.get(Referral, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not row.reward_currency:
        return []
    referrer = ctx.db.scalar(
        select(ReferralCode.referrer_ref).where(
            ReferralCode.tenant_id == ctx.tenant_id, ReferralCode.id == row.code_id
        )
    )
    try:
        partner = rewards()
    except ActionRefused:
        return []
    return partner.choices(ctx, referrer, row.reward_currency)


def locked_with(db: Any, tenant_id: UUID, record_id: UUID) -> Any:
    row = db.get(Referral, record_id)
    if row is None or row.tenant_id != tenant_id or not row.reward_currency:
        return {}
    referrer = db.scalar(
        select(ReferralCode.referrer_ref).where(
            ReferralCode.tenant_id == tenant_id, ReferralCode.id == row.code_id
        )
    )
    try:
        partner = rewards()
    except ActionRefused:
        return {}  # said when it is pressed
    return partner.locks(db, tenant_id, referrer, row.reward_currency)


def locked_with_credit(db: Any, tenant_id: UUID, record_id: UUID) -> Any:
    try:
        partner = rewards()
    except ActionRefused:
        return {}  # said when it is pressed
    return partner.credit_locks(db, tenant_id, record_id)


def approve(ctx: ListContext, record_id: str, values: Any) -> None:
    row = ctx.db.get(Referral, UUID(str(record_id)))
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.reward_state != RewardState.WAITING
    ):
        raise ActionRefused(NONE_SET)
    row.reward_state = RewardState.APPROVED
    ctx.db.flush()


def _given_in_a_year(ctx: ListContext, referrer_refs: tuple[str, ...]) -> Decimal:
    codes = ctx.db.scalars(
        # locked: two rewards to one referrer are counted one after the other
        select(ReferralCode.id)
        .where(
            ReferralCode.tenant_id == ctx.tenant_id,
            ReferralCode.referrer_ref.in_(referrer_refs),
        )
        .order_by(ReferralCode.id)
        .with_for_update()
    ).all()
    total = ctx.db.scalar(
        select(func.sum(Referral.reward_amount)).where(
            Referral.tenant_id == ctx.tenant_id,
            Referral.code_id.in_(codes),
            Referral.reward_state == RewardState.GIVEN,
            Referral.qualified_at >= ctx.now - timedelta(days=365),
        )
    )
    return Decimal(total or 0)


def give(ctx: ListContext, row: Any, reason: str, key: Any, chosen: str = "") -> None:
    """Credit the referrer and mark the reward given, in one save."""
    partner = rewards()
    if row.reward_state == RewardState.CANCELLED:
        raise ActionRefused(TAKEN_BACK)
    if not row.reward_amount or row.reward_state == RewardState.NONE:
        raise ActionRefused(NONE_SET)
    if row.reward_state != RewardState.APPROVED:
        raise ActionRefused(NOT_APPROVED)
    if not partner.has_paid(ctx, row.referred_subject_ref, row.attributed_at):
        raise ActionRefused(NOT_PAID)
    referrer = ctx.db.scalar(
        select(ReferralCode.referrer_ref).where(
            ReferralCode.tenant_id == ctx.tenant_id, ReferralCode.id == row.code_id
        )
    )
    person = partner.of_person(ctx.db, ctx.tenant_id, referrer)
    if row.referred_subject_ref in person:  # put together since
        raise ActionRefused(SAME_PERSON)
    limit = int(resolve(ctx.db, REWARD_LIMIT, tenant_id=ctx.tenant_id))
    if limit and _given_in_a_year(ctx, person) + row.reward_amount > limit:
        raise ActionRefused(OVER_LIMIT)
    partner.give(
        ctx,
        referral_id=row.id,
        referrer_ref=referrer,
        amount=row.reward_amount,
        currency=row.reward_currency,
        reason=reason or "Referral reward",
        key=key,
        chosen=chosen,
    )
    row.reward_state = RewardState.GIVEN
    row.status = ReferralStatus.REWARDED
    ctx.db.flush()


def take_back(ctx: ListContext, row: Any, reason: str, key: Any) -> None:
    """A reward given by mistake, or for a payment that did not stand: the
    credit is reduced and the referral stays qualified, never rewarded again."""
    partner = rewards()
    if row.reward_state != RewardState.GIVEN:
        raise ActionRefused(NOT_GIVEN)
    partner.take_back(ctx, referral_id=row.id, reason=reason, key=key)
    row.reward_state = RewardState.CANCELLED
    row.status = ReferralStatus.QUALIFIED
    ctx.db.flush()
