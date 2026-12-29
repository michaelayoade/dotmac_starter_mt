"""Has this money already come in by another road?

Asked of money typed by hand (an entry, a deposit on an order): the same
account, amount and currency within some days from another source is refused
until somebody says, with a reason, that it is another payment. Money a
provider or a bank line confirms is never held back: it goes on the account at
once, and whoever booked it reports a second look (``paid_twice_words``). Money
given back or bounced does not count. The same source twice (a monthly payer by
one provider) is not asked. Because it is the command that asks, a preview of
the booking shows it before anything is booked.

A bank's reference typed by a person and the same one in a payments file are one
transfer, whatever amount or customer each says (``refuse_reference_in``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID
from zlib import crc32

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.money import Money
from dotmac_kernel.role_rights import held_codes
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_billing import models, payment_banks, service
from dotmac_billing.bounce_rows import bounce_stands
from dotmac_billing.contracts import AcceptSettlementV1
from dotmac_billing.errors import BillingRuleViolation

PAID_TWICE_DAYS: Final = SettingSpec(
    domain=SettingDomain("billing"),
    key="paid_twice_days",
    value_type=SettingValueType.integer,
    default=7,
    label="Days within which the same amount from another source is questioned",
)
SAME_LINES_DAYS: Final = SettingSpec(
    domain=SettingDomain("billing"),
    key="same_lines_days",
    value_type=SettingValueType.integer,
    default=30,
    label="Days within which an invoice of the same lines is pointed out",
)
register_specs([PAID_TWICE_DAYS, SAME_LINES_DAYS])

#: Evidence of money a provider or a bank line confirmed.
_CONFIRMED: Final = frozenset({"provider_settled", "uploaded_proof"})


def _stands(db: Session, tenant_id: UUID, row: models.ConfirmedSettlement) -> bool:
    """Not bounced or reversed, and not all given back."""
    if not service._settlement_has_active_backing(
        db, scope=TenantScope(tenant_id), settlement=row
    ):
        return False
    return Decimal(str(db.scalar(_gone_back(tenant_id, row.id)))) < row.amount


def _gone_back(tenant_id: UUID, settlement_id: UUID) -> Any:
    """The query of how much of a payment has gone back, bounces included."""
    effect = models.AllocationEffect
    of_it = (effect.tenant_id == tenant_id, effect.settlement_id == settlement_id)
    refunds = select(effect.id).where(*of_it, effect.effect_kind == "refund")
    return select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
        *of_it,
        or_(
            effect.effect_kind == "refund",
            effect.offsets_allocation_id.in_(refunds),
        ),
    )


def _never_came_in(
    db: Session, tenant_id: UUID, row: models.ConfirmedSettlement
) -> bool:
    """Only such a payment frees its reference: reversed as entered wrongly, or
    recorded as bounced with nothing of it gone back any other way. A bank's
    reference is one transfer: money paid back did come in."""
    if not service._settlement_has_active_backing(
        db, scope=TenantScope(tenant_id), settlement=row
    ):
        return True
    if _stands(db, tenant_id, row):
        return False  # something of it is still here
    bounce = models.BouncedMoney
    bounced = select(bounce.posting_group_id).where(
        bounce.tenant_id == tenant_id,
        bounce.settlement_id == row.id,
        bounce.posting_group_id.is_not(None),
        bounce_stands(),
    )
    if db.scalar(bounced.limit(1)) is None:
        return False
    group = models.AllocationEffect.posting_group_id
    otherwise = _gone_back(tenant_id, row.id).where(group.not_in(bounced))
    return Decimal(str(db.scalar(otherwise))) == 0


def payment_stands(db: Session, tenant_id: UUID, settlement_id: UUID) -> bool:
    """For a module that acts on a payment later than the save that booked it."""
    row = db.get(models.ConfirmedSettlement, settlement_id)
    return (
        row is not None and row.tenant_id == tenant_id and _stands(db, tenant_id, row)
    )


def paid_twice_days(db: Session, tenant_id: UUID) -> int:
    """The setting, for a module that asks the same question of its own records."""
    return int(resolve(db, PAID_TWICE_DAYS, tenant_id=tenant_id))


def _other(
    db: Session,
    *,
    tenant_id: UUID,
    billing_account_id: UUID,
    amount: Money,
    on: datetime,
    source_system: str,
) -> tuple[str, datetime] | None:
    """(source key, day) of what may be the same money from another source."""
    days = paid_twice_days(db, tenant_id)
    if days <= 0:
        return None
    seen = models.ConfirmedSettlement
    found = db.scalars(
        select(seen)
        .where(
            seen.tenant_id == tenant_id,
            seen.billing_account_id == billing_account_id,
            seen.currency == amount.currency.code,
            seen.amount == amount.amount,
            seen.source_system != source_system,
            seen.passed_from_settlement_id.is_(None),
            seen.occurred_at >= on - timedelta(days=days),
            seen.occurred_at <= on + timedelta(days=days),
        )
        .order_by(seen.occurred_at.desc())
    )
    return next(
        (
            (row.source_settlement_key, row.occurred_at)
            for row in found
            if _stands(db, tenant_id, row)
        ),
        None,
    )


def _words(db: Session, tenant_id: UUID, found: tuple[str, datetime]) -> str:
    day = company_day(db, tenant_id, found[1])
    return (
        f"The same amount came in on {day:%d %B %Y} ({found[0]}). "
        "If this is another payment, say so with a reason."
    )


def paid_twice_words(
    db: Session,
    tenant_id: UUID,
    billing_account_id: UUID,
    amount: Money,
    on: datetime,
    source_system: str,
) -> str:
    """The question for money about to be booked; empty where there is none."""
    found = _other(
        db,
        tenant_id=tenant_id,
        billing_account_id=billing_account_id,
        amount=amount,
        on=on,
        source_system=source_system,
    )
    return "" if found is None else _words(db, tenant_id, found)


def refuse_paid_twice(
    db: Session, *, tenant_id: UUID, command: AcceptSettlementV1
) -> None:
    """Refuse with ``billing.paid_twice``; ``details["other"]`` names the source
    key of what may be the same money. Locks the account, so two roads at once
    take their turn."""
    if command.another_payment.strip() or command.confirmation_evidence in _CONFIRMED:
        return
    account = models.BillingAccount
    db.execute(
        select(account.id)
        .where(account.tenant_id == tenant_id, account.id == command.billing_account_id)
        .with_for_update()
    )
    seen = models.ConfirmedSettlement
    same_source = db.scalar(
        select(seen.id).where(
            seen.tenant_id == tenant_id,
            seen.source_system == command.source_system,
            seen.source_settlement_key == command.source_settlement_key,
        )
    )
    if same_source is not None:
        return  # asked again: the replay rules answer it
    found = _other(
        db,
        tenant_id=tenant_id,
        billing_account_id=command.billing_account_id,
        amount=command.amount,
        on=command.occurred_at,
        source_system=command.source_system,
    )
    if found is not None:
        raise BillingRuleViolation(
            "paid_twice", _words(db, tenant_id, found), other=found[0]
        )


#: The two roads a person brings a bank's own reference by. A provider's, a bank
#: line's and a sales deposit's keys are not asked about.
_TYPED_OR_FILED: Final = ("by_hand", "import")
#: References share this many locks, so that a long file holds no more.
_STRIPES: Final = 64
_SPACES: Final = (" ", "\t", "\n", "\r", "\u00a0")


def _as_typed(reference: str) -> str:
    """Spaces and capitals make no other payment."""
    for space in _SPACES:
        reference = reference.replace(space, "")
    return reference.lower()


def reference_stripe(reference: str) -> int:
    return crc32(_as_typed(reference).encode()) % _STRIPES


def lock_stripe(db: Session, tenant_id: UUID, stripe: int) -> None:
    """To the end of the save. Taken after the accounts and the banks on every
    road. SQLite (unit cases) has one writer."""
    if db.get_bind().dialect.name != "postgresql":
        return
    key = f"billing.bank_reference:{tenant_id}:{stripe}"
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def refuse_reference_in(
    db: Session, *, tenant_id: UUID, command: AcceptSettlementV1
) -> None:
    """Refuse with ``billing.reference_in`` a typed or filed payment whose
    reference stands on another of them in the same bank account;
    ``details["other"]`` is that payment's id. A payment that names no bank may
    be in any. Two at the same moment take their turn on the reference: the
    account's lock is not shared between two customers."""
    if command.source_system not in _TYPED_OR_FILED:
        return
    bank = getattr(command, "cash_destination_ref", None) or ""
    if bank:
        payment_banks.lock_bank(db, tenant_id, bank)
    lock_stripe(db, tenant_id, reference_stripe(command.source_settlement_key))
    if command.another_payment.strip():
        return
    seen = models.ConfirmedSettlement
    same_row = db.scalar(
        select(seen.id).where(
            seen.tenant_id == tenant_id,
            seen.source_system == command.source_system,
            seen.source_settlement_key == command.source_settlement_key,
            seen.billing_account_id == command.billing_account_id,
        )
    )
    if same_row is not None:
        return  # asked again: the replay rules answer it
    reference = seen.source_settlement_key
    for space in _SPACES:
        reference = func.replace(reference, space, "")
    found = db.scalars(
        select(seen)
        .where(
            seen.tenant_id == tenant_id,
            seen.source_system.in_(_TYPED_OR_FILED),
            seen.currency == command.amount.currency.code,
            seen.passed_from_settlement_id.is_(None),
            func.lower(reference) == _as_typed(command.source_settlement_key),
        )
        .order_by(seen.observed_at, seen.id)
    )
    for row in found:
        there = payment_banks.bank_of(db, tenant_id, row.id)
        if bank and there and bank != there:
            continue
        if not _never_came_in(db, tenant_id, row):
            raise BillingRuleViolation(
                "reference_in",
                "A payment with this reference is already in. If this is another "
                "payment, say so with a reason.",
                other=str(row.id),
            )


def whose_account(
    db: Session, tenant_id: UUID, account_id: UUID, viewer_id: UUID
) -> str:
    """The account named, only for who may read accounts."""
    # late: the account's names reach the commands, which reach this file
    from dotmac_billing.account_holder import account_in_words

    if "billing.account.read" not in held_codes(db, tenant_id, viewer_id):
        return "an account you may not see"
    return account_in_words(db, tenant_id, account_id)


def reference_in_words(
    db: Session, tenant_id: UUID, settlement_id: str, viewer_id: UUID | None
) -> str:
    """The first payment: its amount and day, and on a screen whose it is for
    ``viewer_id``. ``None``: the words are kept, so no name is in them."""
    row = db.get(models.ConfirmedSettlement, UUID(settlement_id))
    amount = row.amount.quantize(Decimal(1).scaleb(-row.minor_units))
    day = company_day(db, tenant_id, row.occurred_at)
    said = f"{amount:,} {row.currency}, {day:%d %B %Y}"
    if viewer_id is not None:
        said += f", {whose_account(db, tenant_id, row.billing_account_id, viewer_id)}"
    return (
        f"A payment with this reference is already in: {said}. "
        "If this is another payment, say why."
    )


def received_as(
    db: Session, *, tenant_id: UUID, source_key: str, amount: Money
) -> bool:
    """Whether this much is on an account under this source key."""
    seen = models.ConfirmedSettlement
    return (
        db.scalar(
            select(seen.id)
            .where(
                seen.tenant_id == tenant_id,
                seen.source_settlement_key == source_key,
                seen.currency == amount.currency.code,
                seen.amount == amount.amount,
            )
            .limit(1)
        )
        is not None
    )


class _Ask:
    """Billing's answer to another module's "paid twice?" point."""

    def ask(
        self,
        db: Session,
        tenant_id: UUID,
        billing_account_id: UUID,
        amount: Money,
        on: datetime,
        source_system: str,
    ) -> str:
        return paid_twice_words(
            db, tenant_id, billing_account_id, amount, on, source_system
        )


#: For ``sales.paid_twice``.
SALES_PAID_TWICE: Final = Partner("billing", _Ask())
