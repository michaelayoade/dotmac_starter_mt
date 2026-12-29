"""Add-ons a customer adds to their own service, asked for as a change request.

A link of service changes and subscriptions: it offers what staff can add, ticked
for customers, at its published price, and adds it by the same command staff use.
Nothing runs while its switch is off (``service_changes.portal.add_ons``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import STAFF, ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_service_changes.settings import ADD_ONS
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.cadence import CollectionTiming
from dotmac_subscriptions.charges import _asked
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.open_to import _named
from dotmac_subscriptions.pages import (
    _add_add_on,
    _add_on_prices,
    _from_an_unbilled_period,
    _terms_lines,
)
from dotmac_subscriptions.plan_change import next_day, waiting_upgrade
from dotmac_subscriptions.rows import paid_ahead_row, said_row
from dotmac_subscriptions.service import _stored_utc
from dotmac_subscriptions.sold_in import refusal
from dotmac_subscriptions.speeds import gives_no_speed

WHY: Final = "Asked for by the customer"


@dataclass(frozen=True, slots=True)
class _Found:
    price: OfferVersionPrice
    plan: Offer


def _context(
    db: Session, tenant_id: UUID, actor: str, now: datetime, key: str = ""
) -> ListContext:
    """The command acts for the request: itself, with no person's rights."""
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=None,
        actor_id=actor,
        now=now,
        permissions=frozenset(),
        key=key,
        audience=STAFF,
    )


def _apart(said: str) -> tuple[str, date | None]:
    """The price and the first day of the words a customer agreed."""
    price, _, day = said.rpartition(", from ")
    try:
        return price, datetime.strptime(day, "%d %B %Y.").date()
    except ValueError:
        return price, None


def _still_agreed(now_said: str, agreed: str, today: date) -> bool:
    """Never another price and never an earlier day; a later day only when the
    agreed one has passed."""
    price, day = _apart(now_said)
    was_price, was_day = _apart(agreed)
    if not price or price != was_price or day is None or was_day is None:
        return False
    return day == was_day or (was_day < today and day > was_day)


def _idle(db: Session, price: OfferVersionPrice, own: OfferVersion | None) -> bool:
    extra = db.get(OfferVersion, price.offer_version_id)
    return extra is not None and own is not None and gives_no_speed(extra, own)


class _AddOns:
    def offered(
        self, db: Session, tenant_id: UUID, subscription_id: UUID, now: datetime
    ) -> list[tuple[str, str]]:
        """``(plan code, name)`` of the add-ons the customer may add now."""
        ctx = _context(db, tenant_id, "portal", now)
        return [
            (code, found.plan.name)
            for code, found in self._open(ctx, subscription_id).items()
        ]

    def quote(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID,
        code: str,
        now: datetime,
    ) -> str | None:
        """What it costs each period and from which day; None: not possible."""
        ctx = _context(db, tenant_id, "portal", now)
        found = self._open(ctx, subscription_id).get(code)
        day = None if found is None else self._day(ctx, subscription_id)
        if found is None or day is None:
            return None
        lines = _terms_lines(ctx, subscription_id)
        own = next(line for line in lines if not line.add_on)
        taxed = "tax included" if own.price_includes_tax else "without tax"
        return (
            f"{found.plan.name[:120]}: {found.price.currency} "
            f"{found.price.amount.normalize():f} each period, {taxed}, "
            f"from {day:%d %B %Y}."
        )

    def add(
        self,
        db: Session,
        tenant_id: UUID,
        request_id: UUID,
        subscription_id: UUID | None,
        code: str,
        *,
        agreed: str,
        actor_ref: str,
        now: datetime,
    ) -> str:
        """Add it, or say what it waits for. Never at another price or day than
        was agreed."""
        if subscription_id is None:
            return "Waiting: this service has no subscription"
        ctx = _context(db, tenant_id, actor_ref, now, key=str(request_id))
        said = self.quote(db, tenant_id, subscription_id, code, now)
        if said is None:
            return "Waiting: this add-on can't be added to this service now"
        today = company_day(db, tenant_id, now)
        if not _still_agreed(said[:255].strip(), agreed, today):
            return "Waiting: the price or the day changed since it was agreed"
        found = self._open(ctx, subscription_id)[code]
        try:
            _add_add_on(
                ctx,
                subscription_id,
                {
                    "add_on": str(found.price.id),
                    "quantity": 1,
                    "from_day": self._day(ctx, subscription_id),
                    "why": WHY,
                },
            )
        except (ActionRefused, ConflictError, NotFoundError):
            return "Waiting: the add-on could not be added"
        return ""

    def _open(self, ctx: ListContext, subscription_id: UUID) -> dict[str, _Found]:
        """What staff could add, narrowed to what the customer may choose: never
        an extra that gives no more speed than the plan, which would only cost."""
        db, tenant_id = ctx.db, ctx.tenant_id
        contract = db.get(SubscriptionContract, subscription_id)
        if (
            contract is None
            or contract.tenant_id != tenant_id
            or str(contract.status) != "active"
            or waiting_upgrade(db, tenant_id, subscription_id)
        ):
            return {}
        allowed = [UUID(key) for key, _ in _add_on_prices(ctx, str(subscription_id))]
        if not allowed:
            return {}
        rows = db.execute(
            select(OfferVersionPrice, Offer)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .join(Offer, Offer.id == OfferVersion.offer_id)
            .where(
                OfferVersionPrice.tenant_id == tenant_id,
                OfferVersionPrice.id.in_(allowed),
                OfferVersion.effective_from <= ctx.now,
                (OfferVersion.effective_until.is_(None))
                | (OfferVersion.effective_until > ctx.now),
                Offer.status == "published",
                Offer.customers_may_choose.is_(True),
            )
            .order_by(Offer.code, OfferVersion.version)
        ).all()
        held: dict[str, Decimal] = {}
        own: OfferVersion | None = None
        for line in _terms_lines(ctx, subscription_id):
            if not line.add_on:
                own = db.get(OfferVersion, line.offer_version_id)
            else:
                held[line.product_link_ref] = (
                    held.get(line.product_link_ref, Decimal(0)) + line.quantity
                )
        found: dict[str, _Found] = {}
        for price, plan in rows:  # the newest version of a plan wins
            if (
                held.get(str(plan.id), Decimal(0)) < (plan.add_on_most or 1)
                and not _idle(db, price, own)
                and _named(db, tenant_id, plan.id, contract.customer_id)
                and not refusal(
                    db, tenant_id, plan.id, subscription_id, contract.customer_id
                )
            ):
                found[plan.code] = _Found(price, plan)
        return found

    def _day(self, ctx: ListContext, subscription_id: UUID) -> date | None:
        """The first day new terms may begin: today, or, billed ahead, the first
        period not invoiced yet."""
        db, tenant_id = ctx.db, ctx.tenant_id
        current = db.scalar(
            select(SubscriptionContractVersion).where(
                SubscriptionContractVersion.tenant_id == tenant_id,
                SubscriptionContractVersion.contract_id == subscription_id,
                SubscriptionContractVersion.state == "effective",
            )
        )
        lines = [line for line in _terms_lines(ctx, subscription_id) if not line.add_on]
        if (
            current is None
            or len(lines) != 1
            or _stored_utc(current.starts_at) > ctx.now  # a change already waits
        ):
            return None
        history = _asked(db, tenant_id, lines[0].contract_line_key)
        start = ctx.now
        if current.collection_timing == CollectionTiming.advance.value and not (
            history
            and history[-1].period_index is None
            and (
                not said_row(history[-1])
                or paid_ahead_row(
                    db,
                    tenant_id,
                    db.get(SubscriptionContract, subscription_id),
                    history[-1],
                )
            )
        ):
            start = next_day(db, tenant_id, subscription_id, ctx.now)
            billed = history[-1].ends_at if history else None
            if billed is not None:
                start = max(start, _stored_utc(billed))
        day = company_day(db, tenant_id, start)
        try:
            _from_an_unbilled_period(ctx, current, lines[0], day)
        except ActionRefused:
            return None
        return day


ADD_ONS_SIDE: Final = _AddOns()


module = ModuleManifest(
    code="service_changes_add_ons",
    version="0.1.0",
    joins=("service_changes", "subscriptions"),
    effects=("moves_money",),
    switch=ADD_ONS,
    contributions=(
        Contribution(
            "service_changes.add_ons",
            Partner("service_changes_add_ons", ADD_ONS_SIDE),
        ),
    ),
)

__all__ = ["ADD_ONS_SIDE", "module"]
