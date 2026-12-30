"""Order to active service: one line per service that became active."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.dataset_query import computed, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.measures import Measure
from sqlalchemy import literal, select

from dotmac_services import ports
from dotmac_services.definitions import READ
from dotmac_services.models import ServiceInstance

_DATA: Final = "services.activations"


def _spans(
    db: Any, tenant_id: UUID, ids: Any
) -> dict[UUID, tuple[float, float | None]]:
    """``{service: (days from order to active, days of them waiting for the
    customer)}``; a service nobody ordered here is not measured."""
    source = ports.subscriptions()
    if source is None:
        return {}
    rows = db.execute(
        select(
            ServiceInstance.id,
            ServiceInstance.subscription_id,
            ServiceInstance.activated_at,
        ).where(ServiceInstance.tenant_id == tenant_id, ServiceInstance.id.in_(ids))
    ).all()
    total: dict[UUID, float] = {}
    for key, subscription, active in rows:
        facts = (
            None if subscription is None else source.facts(db, tenant_id, subscription)
        )
        ordered = None if facts is None else facts.ordered_at
        if active is not None and ordered is not None and active >= ordered:
            total[key] = (active - ordered).total_seconds() / 86400
    waited = ports.waited(
        db,
        tenant_id,
        {
            key: [str(ref) for ref in (key, subscription) if ref is not None]
            for key, subscription, _ in rows
            if key in total
        },
        {key: active for key, _, active in rows if key in total},
    )
    return {
        key: (days, None if waited is None else waited.get(key, 0.0))
        for key, days in total.items()
    }


def _ours(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, float]:
    return {
        key: round(total - (waiting or 0.0), 2)
        for key, (total, waiting) in _spans(db, scope.tenant_id, ids).items()
    }


def _theirs(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, float]:
    return {
        key: round(waiting, 2)
        for key, (_, waiting) in _spans(db, scope.tenant_id, ids).items()
        if waiting is not None
    }


ACTIVATIONS: Final[Dataset] = query_dataset(
    code=_DATA,
    label="Services made active",
    permission=READ,
    model=ServiceInstance,
    organisation=ServiceInstance.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=ServiceInstance.activated_at,
    fields=(
        field("id", ServiceInstance.id, "Id"),
        field(
            "at",
            ServiceInstance.activated_at,
            "Active since",
            ColumnType.DATETIME,
            uses=Use.LIST,
        ),
        field("record_kind", literal("services.service"), "Kind", uses=Use.LIST),
        field("record", ServiceInstance.id, "Service", uses=Use.LIST),
    ),
    computed=(
        computed(
            "days", "Days to active", _ours, type=ColumnType.DECIMAL, uses=Use.LIST
        ),
        computed(
            "waiting_days",
            "Days waiting for the customer",
            _theirs,
            type=ColumnType.DECIMAL,
            uses=Use.LIST,
        ),
    ),
)


def _measure(
    code: str, label: str, meaning: str, operation: str, value: str
) -> Measure:
    return Measure(
        f"services.{code}",
        label,
        meaning,
        _DATA,
        operation,
        "days",
        False,
        value=value,
        person="",
        team="",
    )


MEASURES: Final = (
    _measure(
        "order_to_active",
        "Order to active service",
        "Middle value of the days from the order to the service being active, "
        "waiting for the customer left out.",
        "median",
        "days",
    ),
    _measure(
        "order_to_active_slowest",
        "Order to active service, slowest tenth",
        "Nine of ten services took this many days or fewer, waiting for the "
        "customer left out.",
        "slowest_tenth",
        "days",
    ),
    _measure(
        "order_waiting_for_customer",
        "Waiting for the customer before service",
        "Middle value of the days an installation waited for the customer.",
        "median",
        "waiting_days",
    ),
)

__all__ = ["ACTIVATIONS", "MEASURES"]
