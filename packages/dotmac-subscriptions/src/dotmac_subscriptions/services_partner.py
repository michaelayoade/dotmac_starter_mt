"""What services reads of a subscription, where services is composed. Services
may not import this module, so the object is handed to it at its point."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.gives_service import needing_a_service
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.money import (
    may_stop_service,
    service_access,
    stops_shut,
)
from dotmac_subscriptions.pages import SALE_SOURCE
from dotmac_subscriptions.rows import (
    RUNNING_SOURCE,
    company_midnight,
    elsewhere,
)
from dotmac_subscriptions.service import _stored_utc
from dotmac_subscriptions.settings import TAKE_OVER_DAYS
from dotmac_subscriptions.statuses import ENDED, PriceSource, causes_of


@dataclass(frozen=True, slots=True)
class Facts:
    """The shape services reads (its ``SubscriptionFacts``)."""

    subscription_id: UUID
    customer_id: UUID
    status: str
    causes: frozenset[str]
    billing_account_id: UUID | None
    specification_ref: str
    label: str
    keeps_on: bool
    unpaid_version: int | None
    #: Off for money and may be stopped now (``money_flows.may_stop_service``).
    may_stop: bool
    number: str
    login_kind: str
    ordered_at: datetime | None
    #: The agreed last day of an ended subscription.
    last_day: date | None
    replaced_by: UUID | None = None
    takes_over: UUID | None = None
    held_until_active: bool = False
    former_labels: frozenset[str] = frozenset()
    stops_shut: bool = False
    charged_elsewhere: bool = False


def _agreed_last_day(row: SubscriptionContract) -> date | None:
    """None for one ended on or before the planned day, or with none agreed."""
    agreed, ended = row.agreed_last_day, row.ended_on
    return agreed if agreed and ended and agreed < ended else None


def _plan_names(db: Session, row: SubscriptionContract) -> frozenset[str]:
    """What the plan's line was called, in every version of the terms."""
    found = db.scalars(
        _lines(row.tenant_id, row.id)
        .with_only_columns(SubscriptionContractLine.description)
        .where(SubscriptionContractLine.add_on.is_(False))
    )
    return frozenset(name for name in found if name)


def _replaced_by(db: Session, row: SubscriptionContract) -> UUID | None:
    """Another customer's subscription in the place of this ended one."""
    if str(getattr(row.status, "value", row.status)) not in ENDED:
        return None
    return db.scalar(
        select(SubscriptionContract.id).where(
            SubscriptionContract.tenant_id == row.tenant_id,
            SubscriptionContract.replaces_id == row.id,
            SubscriptionContract.customer_id.is_not(None),
            SubscriptionContract.customer_id != row.customer_id,
        )
    )


def _took_over(db: Session, row: SubscriptionContract) -> SubscriptionContract | None:
    if row.replaces_id is None:
        return None
    old = db.get(SubscriptionContract, row.replaces_id)
    if old is None or old.tenant_id != row.tenant_id:
        return None
    return None if old.customer_id == row.customer_id else old


def _held_until_active(
    db: Session, row: SubscriptionContract, old: SubscriptionContract | None
) -> bool:
    """A service that ran goes to the new customer at once; it runs for them
    before their subscription is active only as many days as the company says."""
    if old is None or old.started_on is None:
        return False
    if str(getattr(row.status, "value", row.status)) != "waiting":
        return False
    spec = TAKE_OVER_DAYS
    days = resolve_value(db, spec.domain, spec.key, tenant_id=row.tenant_id)
    until = _stored_utc(row.created_at) + timedelta(days=int(str(days)))
    return datetime.now(UTC) >= until


def _lines(tenant_id: UUID, contract_id: UUID) -> Any:
    return (
        select(SubscriptionContractLine)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
    )


def _login_kind(db: Session, contract: SubscriptionContract) -> str:
    """One brought over from another system brings its own login: only what was
    made here (its page or a sale) gets one drafted."""
    if contract.source_code != SALE_SOURCE:
        return ""
    carried = _lines(contract.tenant_id, contract.id).where(
        SubscriptionContractLine.price_source == PriceSource.carried_over
    )
    if db.scalar(carried.limit(1)) is not None:
        return ""
    return dict(needing_a_service(db, contract.tenant_id)).get(contract.id, "")


class ForServices:
    def hold(self, db: Session, tenant_id: UUID, subscription_id: UUID) -> None:
        # the handover's own lock (handover.say): read again once it is ours
        db.scalars(
            select(SubscriptionContract)
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.id == subscription_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()

    def facts(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> Facts | None:
        row = db.get(SubscriptionContract, subscription_id)
        if row is None or row.tenant_id != tenant_id or row.customer_id is None:
            return None
        line = db.scalar(
            _lines(tenant_id, row.id)
            .order_by(SubscriptionContractVersion.version.desc())
            .limit(1)
        )
        # never off for money where another system charges it
        off, version = (
            (False, 0) if elsewhere(row) else service_access(db, tenant_id, str(row.id))
        )
        old = _took_over(db, row)
        return Facts(
            subscription_id=row.id,
            customer_id=row.customer_id,
            status=str(getattr(row.status, "value", row.status)),
            causes=causes_of(row.causes),
            billing_account_id=row.billing_account_id,
            specification_ref="" if line is None else str(line.offer_version_id),
            label=row.description or row.service_number or "Service",
            keeps_on=never_stopped_for_money(db, tenant_id, row.id),
            unpaid_version=version if off else None,
            may_stop=off and may_stop_service(db, tenant_id, str(row.id)),
            number=row.service_number or "",
            login_kind=_login_kind(db, row),
            ordered_at=row.created_at if row.source_code == SALE_SOURCE else None,
            last_day=_agreed_last_day(row),
            replaced_by=_replaced_by(db, row),
            takes_over=None if old is None else old.id,
            held_until_active=_held_until_active(db, row, old),
            former_labels=_plan_names(db, row),
            charged_elsewhere=elsewhere(row),
            stops_shut=stops_shut(db),
        )

    def find(self, db: Session, tenant_id: UUID, words: str) -> tuple[UUID, ...]:
        """The first 50 subscriptions not ended whose number or description
        holds ``words``, newest first."""
        query = select(SubscriptionContract.id).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.customer_id.is_not(None),
            SubscriptionContract.status.not_in(ENDED),
        )
        if words:
            query = query.where(
                or_(
                    SubscriptionContract.service_number.icontains(
                        words, autoescape=True
                    ),
                    SubscriptionContract.description.icontains(words, autoescape=True),
                )
            )
        newest = query.order_by(SubscriptionContract.created_at.desc()).limit(50)
        return tuple(db.scalars(newest))

    def on_account(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[UUID, ...]:
        return tuple(
            db.scalars(
                select(SubscriptionContract.id).where(
                    SubscriptionContract.tenant_id == tenant_id,
                    SubscriptionContract.billing_account_id == billing_account_id,
                )
            )
        )

    def end(self, ctx: ListContext, subscription_id: UUID, reason: str) -> None:
        carry_out(
            ctx,
            SubscriptionContract,
            "end",
            subscription_id,
            key=Key("form", f"service-end:{subscription_id}"),
            reason=reason,
        )

    def running_already(
        self, db: Session, tenant_id: UUID
    ) -> tuple[tuple[UUID, datetime], ...]:
        needing = {found for found, _kind in needing_a_service(db, tenant_id)}
        carried = db.execute(
            select(SubscriptionContract.id, SubscriptionContract.started_on)
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.source_code == RUNNING_SOURCE,
                SubscriptionContract.started_on.is_not(None),
            )
            .order_by(SubscriptionContract.id)
        )
        return tuple(
            (found, company_midnight(db, tenant_id, since))
            for found, since in carried
            if found in needing
        )

    def without_service(self, db: Session, tenant_id: UUID) -> tuple[UUID, ...]:
        # one loaded when the company moved in runs already: the run makes it no
        # record that waits for installation, no login and no command
        carried = set(
            db.scalars(
                select(SubscriptionContract.id).where(
                    SubscriptionContract.tenant_id == tenant_id,
                    SubscriptionContract.source_code == RUNNING_SOURCE,
                )
            )
        )
        return tuple(
            dict.fromkeys(
                found
                for found, _kind in needing_a_service(db, tenant_id)
                if found not in carried
            )
        )


__all__ = ["Facts", "ForServices"]
