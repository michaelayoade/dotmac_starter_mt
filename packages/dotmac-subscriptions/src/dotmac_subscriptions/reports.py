"""The ready reports of subscriptions besides customers gained and lost
(``movements``): the services running now by plan, and what discounts cost."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timedelta
from enum import Enum
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.measures import Measure
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from sqlalchemy import and_, false, func, literal, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.definitions import PLAN_READ, READ
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.statuses import ENDED, SubscriptionStatus

__all__ = ["DATASETS", "MEASURES", "REPORTS"]

_RUNNING: Final = tuple(s.value for s in SubscriptionStatus if s.value not in ENDED)
_contract = SubscriptionContract
_version = SubscriptionContractVersion
_line = SubscriptionContractLine
_charge = SubscriptionLineCharge


def _of_plan(statement: Any) -> Any:
    return statement.join(
        OfferVersion,
        and_(
            OfferVersion.tenant_id == _line.tenant_id,
            OfferVersion.id == _line.offer_version_id,
        ),
    ).join(
        Offer,
        and_(
            Offer.tenant_id == OfferVersion.tenant_id,
            Offer.id == OfferVersion.offer_id,
        ),
    )


def _plain(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    return value.value if isinstance(value, Enum) else value


class _Reader:
    """Written by hand: a plan's name is two records away, which a declared query
    refuses. So it asks for both rights: who may not read plans gets no line."""

    def __init__(
        self,
        *,
        key: Any,
        statement: Callable[[], Any],
        flag: str,
        holds: Any,
        at: Any = None,
    ) -> None:
        self.key, self.statement, self.flag, self.holds = key, statement, flag, holds
        self.at = at

    def _asked(self, scope: TenantScope, query: DatasetQuery) -> Any:
        found = self.statement().where(self.key.table.c.tenant_id == scope.tenant_id)
        if not query.viewer.holds(PLAN_READ):
            return found.where(false())
        if query.filters.get(self.flag) == "true":
            found = found.where(self.holds)
        if self.at is not None and query.period_start:
            found = found.where(
                self.at
                >= datetime.combine(query.period_start, time(), tzinfo=query.zone)
            )
        if self.at is not None and query.period_end:
            end = query.period_end + timedelta(1)
            found = found.where(
                self.at < datetime.combine(end, time(), tzinfo=query.zone)
            )
        if query.ids:
            found = found.where(self.key.in_([UUID(item) for item in query.ids]))
        return found

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        counted = self._asked(scope, query).subquery()
        return int(db.scalar(select(func.count()).select_from(counted)) or 0)

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        asked = self._asked(scope, query)
        if query.after is not None:
            asked = asked.where(self.key > UUID(query.after))
        found = db.execute(asked.order_by(self.key).limit(query.limit + 1)).all()
        rows = [
            {name: _plain(value) for name, value in row._mapping.items()}
            for row in found[: query.limit]
        ]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


# the newest version of a service that has not ended
_NOW: Final = and_(_version.superseded_at.is_(None), _contract.status.in_(_RUNNING))
_GIVEN: Final = and_(
    _charge.discount_used.is_not(None),
    _charge.void_at.is_(None),
    _charge.credit_at.is_(None),
)


def _lines() -> Any:
    return _of_plan(
        select(
            _line.id.label("id"),
            Offer.name.label("plan"),
            _contract.status.label("status"),
            _line.quantity.label("quantity"),
        )
        .join(
            _version,
            and_(
                _version.tenant_id == _line.tenant_id,
                _version.id == _line.contract_version_id,
            ),
        )
        .join(
            _contract,
            and_(
                _contract.tenant_id == _version.tenant_id,
                _contract.id == _version.contract_id,
            ),
        )
    )


def _charges() -> Any:
    return _of_plan(
        select(
            _charge.id.label("id"),
            _charge.due_at.label("at"),
            literal("subscription").label("record_kind"),
            _charge.contract_id.label("record"),
            Offer.name.label("plan"),
            _charge.discount_used.label("discount"),
            _version.currency.label("currency"),
            _GIVEN.label("given"),
        )
        .join(
            _version,
            and_(
                _version.tenant_id == _charge.tenant_id,
                _version.id == _charge.contract_version_id,
            ),
        )
        .join(
            _line,
            and_(
                _line.tenant_id == _charge.tenant_id,
                _line.contract_version_id == _charge.contract_version_id,
                _line.contract_line_key == _charge.contract_line_key,
            ),
        )
    )


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


_LINES: Final = Dataset(
    code="subscriptions.service_lines",
    label="What services are made of, by plan",
    permission=READ,
    reader=_Reader(key=_line.__table__.c.id, statement=_lines, flag="now", holds=_NOW),
    key="id",
    order=("id",),
    columns=(
        _column("id", "Id"),
        _column("plan", "Plan"),
        _column("status", "State"),
        _column("quantity", "Quantity", ColumnType.DECIMAL),
    ),
    filters=(SourceFilter("now", values=("true",), reads=("status",)),),
    holds_no_money=True,
)

_DISCOUNTS: Final = Dataset(
    code="subscriptions.discounted_charges",
    label="Discounts given on charges",
    permission=READ,
    reader=_Reader(
        key=_charge.__table__.c.id,
        statement=_charges,
        flag="given",
        holds=_GIVEN,
        at=_charge.due_at,
    ),
    key="id",
    order=("id",),
    dated=True,
    columns=(
        _column("id", "Id"),
        _column("at", "Due", ColumnType.DATETIME),
        _column("record_kind", "Kind"),
        _column("record", "Service"),
        _column("plan", "Plan"),
        _column("discount", "Discount", ColumnType.MONEY),
        _column("currency", "Currency"),
        _column("given", "Given and standing", ColumnType.BOOLEAN),
    ),
    filters=(SourceFilter("given", values=("true",), reads=()),),
    currencies={"discount": "currency"},
)

DATASETS: Final = (_LINES, _DISCOUNTS)

MEASURES: Final = (
    Measure(
        "subscriptions.discounts_given",
        "Discounts given",
        "What discounts took off the charges that fell due in the period: the "
        "price without them less what was asked. A voided or credited charge is "
        "left out.",
        _DISCOUNTS.code,
        "sum",
        "money",
        None,
        value="discount",
        currency="currency",
        person="",
        team="",
        where={"given": "true"},
        split_by=("plan",),
    ),
)

REPORTS: Final = (
    ReportDefinition(
        "subscriptions.running_by_plan",
        "Running services by plan",
        ReportShape(
            _LINES.code,
            filters={"now": "true"},
            group_by=("plan", "status"),
        ),
    ),
    ReportDefinition(
        "subscriptions.discounts_by_plan",
        "Discounts given, and what they cost",
        ReportShape(
            _DISCOUNTS.code,
            filters={"given": "true"},
            group_by=("currency", "plan"),
            totals=(Total("discount"),),
        ),
    ),
)
