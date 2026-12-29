"""The link between referrals and billing: a reward is goodwill credit on the
referrer's account, money off what is billed next and never cash. Runs exactly
when referrals, billing, customers and party all run."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_billing import (
    BillingPorts,
    GrantNonCashCredit,
    NonCashCreditClassificationV1,
    NonCashCreditPolicyParameterV1,
    ReduceNonCashCreditGrant,
    accounts_in_words,
    accounts_of_customer,
    billing_commands,
    get_effective_account_terms,
    goodwill_of_source,
    has_paid,
    lock_of_accounts,
    money_of_customer,
)
from dotmac_billing.account_closing import account_is_closed
from dotmac_billing.models import BillingAccount
from dotmac_customers import PARTY_SYSTEM, PartyReferenceRole
from dotmac_customers.models import CustomerAccount, CustomerPartyReference
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import run_command
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.exceptions import DomainError, ForbiddenError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import DEFAULT_ROUNDING, Currency, Money
from dotmac_party import merged_into
from dotmac_party.models import PartyMerge
from sqlalchemy import select, union

from dotmac_referrals import reward

_CLASS = NonCashCreditClassificationV1(
    "referral_reward",
    "referrals",
    "referrals:reward",
    "1",
    fingerprint_of({"referral_reward": "1"}),
    (NonCashCreditPolicyParameterV1("route", "grant"),),
)


def _person(db: Any, tenant_id: UUID, party_ref: str) -> tuple[str, ...]:
    """Every record of this person: the one that stays and all put into it."""
    try:
        kept = merged_into(db, tenant_id, UUID(party_ref))
    except ValueError:
        return (party_ref,)
    found, newest = {kept}, {kept}
    while newest:
        newest = (
            set(
                db.scalars(
                    select(PartyMerge.merged_party_id).where(
                        PartyMerge.tenant_id == tenant_id,
                        PartyMerge.kept_party_id.in_(newest),
                    )
                )
            )
            - found
        )
        found |= newest
    return tuple(sorted(str(one) for one in found))


def _customers(db: Any, tenant_id: UUID, party_ref: str) -> tuple[UUID, ...]:
    """Every customer account of this person. A merge moves the account's party
    and leaves the reference, so both are read."""
    person = _person(db, tenant_id, party_ref)
    ids = []
    for one in person:
        try:
            ids.append(UUID(one))
        except ValueError:
            continue
    link = CustomerPartyReference
    return tuple(
        sorted(
            db.scalars(
                union(
                    select(CustomerAccount.id).where(
                        CustomerAccount.tenant_id == tenant_id,
                        CustomerAccount.party_id.in_(ids),
                    ),
                    select(link.account_id).where(
                        link.tenant_id == tenant_id,
                        link.party_system == PARTY_SYSTEM,
                        link.party_reference.in_(person),
                        link.role == PartyReferenceRole.ACCOUNT_HOLDER,
                    ),
                )
            )
        )
    )


def _accounts(
    db: Any, tenant_id: UUID, referrer_ref: str, currency: str
) -> list[tuple[UUID, int]]:
    """The referrer's open accounts in the currency, with their decimal places."""
    return [
        (account, -unused.as_tuple().exponent)
        for customer in _customers(db, tenant_id, referrer_ref)
        for account, code, unused, _ in money_of_customer(
            db, scope=TenantScope(tenant_id), customer_id=customer
        )
        if code == currency and not account_is_closed(db, tenant_id, account)
    ]


def _reference(db: Any, account_id: UUID) -> str:
    account = db.get(BillingAccount, account_id)
    return "" if account is None else account.external_account_ref


class BillingRewards:
    def choices(
        self, ctx: ListContext, referrer_ref: str, currency: str
    ) -> list[tuple[str, str]]:
        found = _accounts(ctx.db, ctx.tenant_id, referrer_ref, currency)
        if len(found) < 2:
            return []
        ids = [account_id for account_id, _ in found]
        # billing's own words; whose it is only for who reads billing accounts
        words = accounts_in_words(
            ctx.db, ctx.tenant_id, ids, holder=ctx.can("billing.account.read")
        )
        alike = Counter(words[one] for one in ids)
        out = []
        for account_id in ids:
            # what is sent is the reference; it is never what is read (D-1759)
            reference = _reference(ctx.db, account_id)
            label = words[account_id]
            if alike[label] > 1:
                label = f"{label}, {reference[-4:]}"
            out.append((reference, label))
        return out

    def of_person(self, db: Any, tenant_id: UUID, party_ref: str) -> tuple[str, ...]:
        return _person(db, tenant_id, party_ref)

    def locks(self, db: Any, tenant_id: UUID, referrer_ref: str, currency: str) -> Any:
        found = _accounts(db, tenant_id, referrer_ref, currency)
        return lock_of_accounts(tuple(one for one, _ in found)) if found else {}

    def credit_locks(self, db: Any, tenant_id: UUID, referral_id: UUID) -> Any:
        """The account the credit stands on, not the referrer's account today."""
        found = goodwill_of_source(
            db,
            scope=TenantScope(tenant_id),
            source_owner="referrals.reward",
            source_ref=_source(referral_id),
        )
        return {} if found is None else lock_of_accounts((found.billing_account_id,))

    def has_paid(self, ctx: ListContext, party_ref: str, since: datetime) -> bool:
        scope = TenantScope(ctx.tenant_id)
        accounts = tuple(
            account
            for customer in _customers(ctx.db, ctx.tenant_id, party_ref)
            for account in accounts_of_customer(
                ctx.db, scope=scope, customer_id=customer
            )
        )
        return bool(accounts) and has_paid(
            ctx.db, scope=scope, billing_account_ids=accounts, since=since
        )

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
        scope = TenantScope(ctx.tenant_id)
        found = _accounts(ctx.db, ctx.tenant_id, referrer_ref, currency)
        if chosen:  # only one of the referrer's own
            found = [one for one in found if _reference(ctx.db, one[0]) == chosen]
        if len(found) > 1:
            raise ActionRefused(reward.CHOOSE)
        if not found:
            raise ActionRefused(reward.NO_ACCOUNT)
        ((account, places),) = found
        # nothing yet puts goodwill on a prepaid charge
        terms = get_effective_account_terms(
            ctx.db, scope=scope, account_id=account, at=ctx.now
        )
        if terms.contract_type.value != "postpaid":
            raise ActionRefused(reward.PREPAID)
        source = _source(referral_id)
        command = billing_commands(BillingPorts())["billing.goodwill.give"]
        value = GrantNonCashCredit(
            scope,
            account,
            Money(
                amount.quantize(Decimal(1).scaleb(-places), rounding=DEFAULT_ROUNDING),
                Currency(currency, places),
            ),
            _CLASS,
            source,
            "referrals.reward",
            source,
            "1",
            str(ctx.actor_id),
            reason,
            ctx.now,
        )
        try:
            run_command(ctx, command, value, key)
        except ForbiddenError:
            raise ActionRefused(reward.NOT_ALLOWED) from None
        except DomainError:
            raise ActionRefused(reward.NO_ACCOUNT) from None

    def take_back(
        self, ctx: ListContext, *, referral_id: UUID, reason: str, key: Any
    ) -> None:
        scope = TenantScope(ctx.tenant_id)
        found = goodwill_of_source(
            ctx.db,
            scope=scope,
            source_owner="referrals.reward",
            source_ref=_source(referral_id),
        )
        if found is None:
            raise ActionRefused(reward.NOT_FOUND)
        if found.on_invoices:  # taking it off an invoice would make a debt
            raise ActionRefused(reward.USED)
        if not found.unused:
            return  # already reduced in billing by hand
        source = f"referrals.reward.taken_back:{referral_id}"
        command = billing_commands(BillingPorts())["billing.goodwill.reduce"]
        value = ReduceNonCashCreditGrant(
            scope,
            found.grant_id,
            source,
            "referrals.reward",
            source,
            "1",
            str(ctx.actor_id),
            reason,
            ctx.now,
            # exactly what was read: used meanwhile, billing refuses
            Money(
                found.unused.quantize(
                    Decimal(1).scaleb(-found.minor_units), rounding=DEFAULT_ROUNDING
                ),
                Currency(found.currency, found.minor_units),
            ),
        )
        try:
            run_command(ctx, command, value, key)
        except ForbiddenError:
            raise ActionRefused(reward.NOT_ALLOWED_BACK) from None
        except DomainError:
            raise ActionRefused(reward.NOT_TAKEN) from None


def _source(referral_id: UUID) -> str:
    return f"referrals.reward:{referral_id}"


module = ModuleManifest(
    code="referrals_billing",
    version="0.1.0",
    joins=("referrals", "billing", "customers", "party"),
    effects=("none",),
    contributions=(
        Contribution(reward.REWARDS_POINT, Partner("billing", BillingRewards())),
    ),
)

__all__ = ["module"]
