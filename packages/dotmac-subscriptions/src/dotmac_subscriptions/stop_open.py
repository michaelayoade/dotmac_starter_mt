"""What still stands open before an application stops charging (D-1078): asked in
the version that charges, the only one that can read a charge's state. The last
running service isn't handed to another system while any of it stands."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel.contributions import Partner, active_contributions
from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.change_over_health import UNASKED_USE_POINT
from dotmac_subscriptions.charges import _row_key, setup_keys
from dotmac_subscriptions.handed_over_ready import something_left
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    charge_key,
    charged_here,
    open_charges,
    standing_charges,
)
from dotmac_subscriptions.rows import SETUP, SOURCE_KIND, SOURCE_SYSTEM
from dotmac_subscriptions.statuses import ENDED


@dataclass(frozen=True, slots=True)
class Open:
    """One group that stands open, with one record of it to open."""

    words: str
    count: int
    record: str
    example: str
    #: False: listed, but nobody can finish it, so it stops no handover.
    holds: bool = True

    @property
    def said(self) -> str:
        return f"{self.words}: {self.count}."


def _ended(tenant_id: UUID) -> tuple[object, ...]:
    service = SubscriptionContract
    return (
        service.tenant_id == tenant_id,
        service.charged_elsewhere.is_(False),
        service.status.in_(ENDED),
    )


def _waiting_charges(db: Session, tenant_id: UUID) -> list[Open]:
    """Charges of ended services that money flows still waits on. The open ones
    are asked first: an ended service's old charges are not read (D-1188).
    Where nobody charges they can't be looked at, and that is said."""
    if not charged_here():
        return _not_looked_at(db, tenant_id)
    service, row = SubscriptionContract, SubscriptionLineCharge
    standing = [
        key
        for key in open_charges(db, tenant_id, SOURCE_SYSTEM)
        if key.source_kind == SOURCE_KIND
    ]
    if not standing:
        return []
    wanted = set(standing)
    keys: dict[object, UUID] = {}
    setups, lines = [], []
    for key in standing:
        once = key.source_fact_version.partition(".")[0] == SETUP
        (setups if once else lines).append(UUID(key.source_fact_id))
    for at in range(0, len(lines), 5000):
        for asked in db.scalars(
            select(row)
            .join(service, service.id == row.contract_id)
            .where(
                row.tenant_id == tenant_id,
                row.contract_line_key.in_(lines[at : at + 5000]),
                row.free.is_(False),
                *_ended(tenant_id),
            )
        ):
            if (key := _row_key(asked)) in wanted:
                keys[key] = asked.contract_id
    # a difference of a plan change is keyed by the change
    change = SubscriptionPlanChange
    for at in range(0, len(lines), 5000):
        for change_id, contract_id in db.execute(
            select(change.id, change.contract_id)
            .join(service, service.id == change.contract_id)
            .where(
                change.tenant_id == tenant_id,
                change.id.in_(lines[at : at + 5000]),
                *_ended(tenant_id),
            )
        ):
            key = charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(change_id), "0")
            if key in wanted:
                keys[key] = contract_id
    for at in range(0, len(setups), 5000):
        for contract in db.scalars(
            select(service).where(
                *_ended(tenant_id),
                service.id.in_(setups[at : at + 5000]),
                service.setup_price.is_not(None),
            )
        ):
            if contract.setup_price:
                keys |= {k: contract.id for k in setup_keys(contract) if k in wanted}
    found = standing_charges(db, tenant_id, [k for k in standing if k in keys])
    if not found:
        return []
    return [
        Open(
            "Charges of ended services that wait or need a look (pay, withdraw or "
            "stop each on its service)",
            len(found),
            "subscription",
            str(keys[found[0]]),
        )
    ]


def _not_looked_at(db: Session, tenant_id: UUID) -> list[Open]:
    """Ended services that have a charge nobody here can read."""
    service, row = SubscriptionContract, SubscriptionLineCharge
    asked = exists().where(
        row.tenant_id == tenant_id,
        row.contract_id == service.id,
        row.free.is_(False),
    )
    count, example = db.execute(
        select(func.count(), func.min(cast(service.id, String))).where(
            *_ended(tenant_id), or_(asked, service.setup_price > 0)
        )
    ).one()
    if not count:
        return []
    return [
        Open(
            "Ended services whose charges can't be looked at here, where nobody "
            "charges (look in the version that charges)",
            count,
            "subscription",
            str(example),
        )
    ]


def _used_days(db: Session, tenant_id: UUID) -> list[Open]:
    """Used time a refund left unpaid, asked and not finished (D-1231). Money
    flows keeps it by its own key, so it names no service."""
    if not charged_here():
        return []
    found = [
        key
        for key in open_charges(db, tenant_id, "money_flows")
        if key.source_kind == "used_days"
    ]
    if found:
        found = standing_charges(db, tenant_id, found)
    if not found:
        return []
    return [
        Open(
            "Used days asked and not finished (pay, withdraw or stop each under "
            "Charges waiting)",
            len(found),
            "",
            found[0].source_fact_id,
        )
    ]


def _unfinished(db: Session, tenant_id: UUID) -> list[Open]:
    """Ended services with something only a charging version can finish: a
    charge taken back that a person decides, a period to bill again, a last
    part."""
    service = SubscriptionContract
    count, example = db.execute(
        select(func.count(), func.min(cast(service.id, String))).where(
            *_ended(tenant_id), something_left(tenant_id)
        )
    ).one()
    if not count:
        return []
    return [
        Open(
            "Ended services with a credit to decide, a period to bill again or "
            "something not yet billed (open each service)",
            count,
            "subscription",
            str(example),
        )
    ]


def open_before_stop(db: Session, tenant_id: UUID) -> list[Open]:
    """Empty where nothing stands open."""
    found = [
        *_waiting_charges(db, tenant_id),
        *_used_days(db, tenant_id),
        *_unfinished(db, tenant_id),
    ]
    partner: Partner
    for partner in active_contributions(UNASKED_USE_POINT):
        found += [Open(*said) for said in partner.target(db, tenant_id)]
    return found


def last_running(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    """No other service is charged here and still runs."""
    service = SubscriptionContract
    return (
        db.scalar(
            select(service.id)
            .where(
                service.tenant_id == tenant_id,
                service.id != contract_id,
                service.charged_elsewhere.is_(False),
                service.status.not_in(ENDED),
            )
            .limit(1)
        )
        is None
    )


__all__ = ["Open", "last_running", "open_before_stop"]
