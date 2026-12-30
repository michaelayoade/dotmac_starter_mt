"""Dates of a contract and what a signature does to it."""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_commercial_agreements.contract_models import (
    ContractService,
    ContractStatus,
    ContractVersion,
    CustomerContract,
)

#: A contract that still takes a new version and a signature: none does while
#: notice runs.
OPEN: Final = (ContractStatus.OPEN.value,)
_DOMAIN: Final = SettingDomain("commercial_agreements")

#: Renewing without being asked binds somebody: off until switched on.
AUTO_RENEWAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=_DOMAIN,
    key="contract_auto_renewal",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Contracts may renew by themselves",
    description="A term renews only if the customer was told in time.",
)
CUSTOMER_NOTICE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="contract_customer_notice_days",
    value_type=SettingValueType("integer"),
    default=30,
    label="Days before the last day for notice that the customer is told",
    description="0 tells nobody, and then nothing renews by itself.",
)
REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="contract_reminder_days",
    value_type=SettingValueType("integer"),
    default=30,
    label="Days before a contract ends or renews that staff are reminded",
    description="0 never reminds.",
)
TOLD_IN_TIME_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="contract_told_in_time_days",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days before the last day for notice by which the customer must be told",
    description="Told later than this, the term does not renew by itself. It has "
    "to be less than the days before that the customer is told.",
)
SPECS: Final = (AUTO_RENEWAL, CUSTOMER_NOTICE_DAYS, REMINDER_DAYS, TOLD_IN_TIME_DAYS)
register_specs(list(SPECS))


def may_renew(db: Session, tenant_id: UUID) -> bool:
    """Switched on, and the customer is told early enough to still answer."""
    return bool(resolve(db, AUTO_RENEWAL, tenant_id=tenant_id)) and (
        int(resolve(db, CUSTOMER_NOTICE_DAYS, tenant_id=tenant_id))
        > int(resolve(db, TOLD_IN_TIME_DAYS, tenant_id=tenant_id))
        >= 0
    )


def renewal_due(db: Session, contract: Any) -> bool:
    """This term renews: switched on, and the customer was told of this very end
    in time. Asked by notice, a service's last day and the daily run alike, so
    notice never leaves anybody worse off than silence."""
    return (
        contract.renews_months > 0
        and contract.told_for is not None
        and contract.told_for == contract.ends_on
        and may_renew(db, contract.tenant_id)
    )


def signed(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    return (
        db.scalar(
            select(ContractVersion.id)
            .where(
                ContractVersion.tenant_id == tenant_id,
                ContractVersion.contract_id == contract_id,
                ContractVersion.signed_at.is_not(None),
            )
            .limit(1)
        )
        is not None
    )


@dataclass(frozen=True, slots=True)
class ContractEnd:
    """The last day a service under a signed contract can have."""

    last_day: date
    contract_id: UUID
    number: str


def service_last_day(
    db: Session, tenant_id: UUID, subscription_id: UUID, asked_on: date
) -> ContractEnd | None:
    """For whoever ends a service: asked today, the contract's answer. None: no
    signed, running contract holds it, or it has no end and no notice, so the
    service's own rule stands."""
    found: list[ContractEnd] = []
    for contract in db.scalars(
        select(CustomerContract)
        .join(
            ContractService,
            (ContractService.tenant_id == CustomerContract.tenant_id)
            & (ContractService.contract_id == CustomerContract.id),
        )
        .where(
            CustomerContract.tenant_id == tenant_id,
            ContractService.subscription_id == subscription_id,
            ContractService.removed_on.is_(None),
            CustomerContract.status.in_(
                (ContractStatus.OPEN.value, ContractStatus.NOTICE.value)
            ),
        )
        .distinct()
    ):
        if not signed(db, tenant_id, contract.id):
            continue
        day = contract.last_day
        if contract.status == ContractStatus.OPEN.value:
            day = last_day(
                asked_on,
                contract.notice_days,
                contract.ends_on,
                contract.renews_months if renewal_due(db, contract) else 0,
                signed_end(db, contract),
            )
        if day is not None:
            found.append(ContractEnd(day, contract.id, contract.number))
    return max(found, key=lambda one: one.last_day, default=None)


def add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def next_end(anchor: date, after: date, months: int) -> date:
    """The first end of a term after ``after``, counted from the signed end: a
    month's last day comes back after a shorter month."""
    terms = 1
    while (end := add_months(anchor, terms * months)) <= after:
        terms += 1
    return end


def signed_end(db: Session, contract: Any) -> date | None:
    """The end the newest signed version names, before any renewal."""
    return db.scalar(
        select(ContractVersion.ends_on)
        .where(
            ContractVersion.tenant_id == contract.tenant_id,
            ContractVersion.contract_id == contract.id,
            ContractVersion.signed_at.is_not(None),
        )
        .order_by(ContractVersion.version.desc())
        .limit(1)
    )


def last_day(
    received: date,
    notice_days: int,
    ends_on: date | None,
    renews_months: int,
    anchor: date | None = None,
) -> date:
    """No end: the notice itself. Renewing: the first end of a term that leaves
    the notice. A fixed term: its end; ending earlier is a new version."""
    earliest = received + timedelta(days=notice_days)
    if ends_on is None:
        return earliest
    if renews_months <= 0:
        return ends_on
    end = ends_on
    while end < earliest:
        end = next_end(anchor or ends_on, end, renews_months)
    return end


@dataclass(frozen=True, slots=True)
class Waiting:
    """A version the customer is asked to sign."""

    version_id: UUID
    customer_id: UUID
    label: str
    terms_ref: str
    text: str


def waiting(db: Session, tenant_id: UUID, customers: Sequence[UUID]) -> list[Waiting]:
    """The newest unsigned version of each of these customers' open contracts."""
    if not customers:
        return []
    newest = (
        select(
            ContractVersion.contract_id,
            func.max(ContractVersion.version).label("version"),
        )
        .where(ContractVersion.tenant_id == tenant_id)
        .group_by(ContractVersion.contract_id)
        .subquery()
    )
    found = db.execute(
        select(ContractVersion, CustomerContract)
        .join(
            newest,
            (newest.c.contract_id == ContractVersion.contract_id)
            & (newest.c.version == ContractVersion.version),
        )
        .join(
            CustomerContract,
            (CustomerContract.tenant_id == ContractVersion.tenant_id)
            & (CustomerContract.id == ContractVersion.contract_id),
        )
        .where(
            ContractVersion.tenant_id == tenant_id,
            ContractVersion.signed_at.is_(None),
            CustomerContract.status.in_(OPEN),
            CustomerContract.customer_id.in_(customers),
        )
        .order_by(CustomerContract.number)
    )
    return [
        Waiting(
            version.id,
            contract.customer_id,
            f"{contract.number} v{version.version}: {contract.title}",
            f"contract:{contract.number}:{version.version}",
            version.body,
        )
        for version, contract in found
    ]


def is_version(db: Session, tenant_id: UUID, ref: str) -> bool:
    try:
        found = db.get(ContractVersion, UUID(ref))
    except ValueError:
        return False
    return found is not None and found.tenant_id == tenant_id


class NoLongerWaiting(ValueError):
    pass


def mark_signed(
    db: Session, tenant_id: UUID, version_id: UUID, name: str, at: datetime
) -> None:
    """The signature puts the version's terms in force."""
    version = db.get(ContractVersion, version_id)
    if version is None or version.tenant_id != tenant_id:
        raise NoLongerWaiting
    contract = db.scalar(
        select(CustomerContract)
        .where(
            CustomerContract.tenant_id == tenant_id,
            CustomerContract.id == version.contract_id,
        )
        .with_for_update()
    )
    newest = db.scalar(
        select(func.max(ContractVersion.version)).where(
            ContractVersion.tenant_id == tenant_id,
            ContractVersion.contract_id == version.contract_id,
        )
    )
    if (
        contract is None
        or contract.status not in OPEN
        or version.signed_at is not None
        or version.version != newest
    ):
        raise NoLongerWaiting
    version.signed_at = at
    version.signed_name = name[:200]
    contract.ends_on = version.ends_on
    contract.told_for = None
    contract.renews_months = version.renews_months
    contract.notice_days = version.notice_days
    contract.reminded_for = None
    db.flush()
