"""One record a connection read of a network's adverts, kept as facts.

A campaign, set, advert or profile, or one day's figures of one. Whoever reads
the networks hands it here; nothing of that module is imported. A day read again
with other figures is a new fact, and the latest one stands for the day: figures
are never added up across readings. A figure that was not sent is not kept, so
it is never a 0.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_media_observations.contracts import (
    CountValue,
    EntityDisposition,
    EntityObservation,
    ExactMoney,
    HierarchyObservation,
    InvalidObservation,
    MetricDefinitionDeclaration,
    MetricObservation,
    MetricSemantic,
    MetricValue,
    MetricValueType,
    NodeTypeDeclaration,
    ObservationSource,
)
from dotmac_media_observations.models import MetricDefinition, NodeDefinition
from dotmac_media_observations.service import (
    declare_metric,
    declare_node_type,
    record_entity,
    record_hierarchy,
    record_metric,
)

__all__ = ["receive"]

#: A declaration is the same each time it is made, its moment included.
_EPOCH: Final = datetime(2026, 1, 1, tzinfo=UTC)
_BY: Final = "connections"
_METRICS: Final = {
    "seen": ("advert.seen", "Seen", MetricSemantic.IMPRESSIONS),
    "clicks": ("advert.clicks", "Clicks", MetricSemantic.CLICKS),
    "spend": ("advert.spend", "Spend reported", MetricSemantic.SPEND),
}


def _text(value: object, limit: int = 255) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _moment(value: object) -> datetime:
    try:
        said = datetime.fromisoformat(_text(value, 40).replace("Z", "+00:00"))
    except ValueError:
        raise InvalidObservation("the record says no moment") from None
    return said if said.tzinfo else said.replace(tzinfo=UTC)


def _node(db: Session, tenant_id: UUID, level: str) -> None:
    if db.scalar(
        select(NodeDefinition.id).where(
            NodeDefinition.tenant_id == tenant_id,
            NodeDefinition.code == level,
            NodeDefinition.version == 1,
        )
    ):
        return
    declare_node_type(
        db,
        NodeTypeDeclaration(
            tenant_id, level, 1, level.title(), {}, _BY, declared_at=_EPOCH
        ),
    )


def _metric(db: Session, tenant_id: UUID, figure: str) -> str:
    code, label, semantic = _METRICS[figure]
    if not db.scalar(
        select(MetricDefinition.id).where(
            MetricDefinition.tenant_id == tenant_id,
            MetricDefinition.code == code,
            MetricDefinition.version == 1,
        )
    ):
        money = semantic == MetricSemantic.SPEND
        declare_metric(
            db,
            MetricDefinitionDeclaration(
                tenant_id=tenant_id,
                code=code,
                version=1,
                label=label,
                value_type=MetricValueType.MONEY if money else MetricValueType.COUNT,
                unit="money" if money else "count",
                semantic=semantic,
                declared_by=_BY,
                declared_at=_EPOCH,
            ),
        )
    return code


def _values(payload: dict[str, Any]) -> dict[str, MetricValue]:
    """The figures that were sent, and no others."""
    out: dict[str, MetricValue] = {}
    for figure in ("seen", "clicks"):
        if (value := payload.get(figure)) is not None:
            out[figure] = CountValue(int(value))
    spend, currency = _text(payload.get("spend"), 40), _text(payload.get("currency"), 3)
    if spend and currency:
        try:
            amount = Decimal(spend)
        except InvalidOperation:
            raise InvalidObservation("the spend is not a number") from None
        places = max(2, -int(amount.as_tuple().exponent))
        out["spend"] = ExactMoney(amount, currency.upper(), min(places, 9))
    return out


def receive(db: Session, record: Any) -> None:
    """``record`` has ``tenant_id``, ``installation_id``, ``provider_event_id``
    and ``payload``. A payload with a ``day`` is one day's figures."""
    payload = record.payload
    tenant_id = record.tenant_id
    account, ref = _text(payload.get("account")), _text(payload.get("ref"))
    level = _text(payload.get("level"), 80).lower()
    system = _text(payload.get("platform"))

    def source(suffix: str = "") -> ObservationSource:
        identity = f"{record.provider_event_id}{suffix}"[:255]
        return ObservationSource(
            tenant_id=tenant_id,
            installation_ref=str(record.installation_id),
            source_system=system,
            source_observation_id=identity,
            observed_at=_moment(payload.get("observed_at")),
            received_at=datetime.now(UTC),
            transport_receipt_ref=identity,
            normalization_version=1,
        )

    if "day" in payload:
        try:
            day = date.fromisoformat(_text(payload.get("day"), 10))
        except ValueError:
            raise InvalidObservation("the figures say no day") from None
        # the network's own day, held at the same hours whenever it is read
        start = datetime(day.year, day.month, day.day, tzinfo=UTC)
        for figure, value in _values(payload).items():
            record_metric(
                db,
                MetricObservation(
                    source=source(f":{figure}"),
                    external_account_ref=account,
                    entity_ref=ref,
                    metric_code=_metric(db, tenant_id, figure),
                    metric_version=1,
                    period_start=start,
                    period_end=start + timedelta(days=1),
                    value=value,
                ),
            )
        return
    _node(db, tenant_id, level)
    coverage = _text(payload.get("coverage"), 200)
    record_entity(
        db,
        EntityObservation(
            source=source(),
            external_account_ref=account,
            entity_ref=ref,
            node_code=level,
            node_version=1,
            name=_text(payload.get("name"), 500) or None,
            state=_text(payload.get("state"), 120) or "not said",
            disposition=EntityDisposition.PRESENT,
            properties={"coverage": coverage} if coverage else {},
        ),
    )
    parent = _text(payload.get("parent_ref"))
    if parent and parent != ref:
        record_hierarchy(
            db,
            HierarchyObservation(
                source=source(":parent"),
                external_account_ref=account,
                child_entity_ref=ref,
                parent_entity_ref=parent,
            ),
        )
