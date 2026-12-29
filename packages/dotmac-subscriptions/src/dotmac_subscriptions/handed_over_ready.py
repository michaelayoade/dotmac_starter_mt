"""The readiness check of an application that stops charging: a service that was
made while somebody charged carries no mark, so it would be neither charged nor,
waiting, ever started. Hand each one over first, in the version that charges."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.models import Tenant
from dotmac_kernel.session_runtime import resolve_database_runtime
from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.statuses import ENDED


def all_handed_over() -> bool:
    runtime = resolve_database_runtime()
    with runtime.engine.connect() as connection:
        tenants = list(connection.execute(select(Tenant.__table__.c.id)).scalars())
    for tenant_id in tenants:
        with runtime.tenant_session(tenant_id) as db:
            _nothing_left(db, tenant_id)
    return True


def something_left(tenant_id: UUID) -> ColumnElement[bool]:
    """A service with something only a version that charges can finish, as its
    own columns and rows say it."""
    service = SubscriptionContract
    row, change, ahead = (
        SubscriptionLineCharge,
        SubscriptionPlanChange,
        SubscriptionNextPeriod,
    )
    return or_(
        service.end_owed.is_(True),
        service.held_for_payment.is_(True),
        exists().where(
            row.tenant_id == tenant_id,
            row.contract_id == service.id,
            or_(row.ask_again.is_(True), row.credit_left.is_(True)),
        ),
        exists().where(
            change.tenant_id == tenant_id,
            change.contract_id == service.id,
            or_(
                change.state == "waiting",
                and_(change.state == "applied", change.booked.is_(False)),
            ),
        ),
        exists().where(
            ahead.tenant_id == tenant_id,
            ahead.contract_id == service.id,
            ahead.state.in_(("waiting", "held")),
        ),
    )


def _nothing_left(db: Session, tenant_id: UUID) -> None:
    """One counted question, asked at every health question: no unmarked service
    still runs, and no ended one has something only a version that charges can
    finish. What a charge stands at can't be asked here (the health page says so).
    """
    service = SubscriptionContract
    left, name = db.execute(
        select(
            func.count(),
            func.min(func.coalesce(service.service_number, service.description)),
        ).where(
            service.tenant_id == tenant_id,
            service.charged_elsewhere.is_(False),
            or_(service.status.not_in(ENDED), something_left(tenant_id)),
        )
    ).one()
    if left:
        raise RuntimeError(
            f"subscriptions: {left} services are not handed over to another system "
            f"or not finished here (one of them: {name}). Start the version that "
            "charges, finish them and hand each running one over first."
        )


__all__ = ["all_handed_over", "something_left"]
