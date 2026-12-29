"""What each service used in a period, and where it was not read or never
counted: never a smaller number and never zero (``counting.used_between``).

Whoever keeps services says which there are, by the point
``usage.counted_services``: a ``Partner`` whose target is
``(db, tenant_id, first, last) -> {service_id: customer_id or None}``. Without
one only the services that have a counter are listed.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Final
from uuid import UUID

from dotmac_customers import customers_by_id
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_usage.counting import unread_days, used_between
from dotmac_usage.models import UsageMeter

__all__ = ["COUNTED_POINT", "DATASETS", "REPORTS"]

_DATA: Final = "usage.by_service"
COUNTED_POINT: Final = "usage.counted_services"
_READ, _NOT_READ, _NOT_COUNTED = "read", "not read", "not counted"
#: Without a chosen period: the last so many days.
_DAYS: Final = 30


def _known(
    db: Session, tenant_id: UUID, first: date, last: date
) -> dict[UUID, UUID | None]:
    """Every service the module that keeps them says ran in the period."""
    try:
        keepers = active_contributions(COUNTED_POINT)
    except ContributionError:
        return {}
    found: dict[UUID, UUID | None] = {}
    for one in keepers:
        found |= one.target(db, tenant_id, first, last)  # type: ignore[attr-defined]
    return found


class _Reader:
    def _services(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> tuple[list[tuple[str, UUID, UUID | None, bool]], date, date]:
        """``(row id, service, customer, has a counter)``, in order."""
        today: date = query.moment.astimezone(query.zone).date()
        last = min(query.period_end or today, today)
        first = query.period_start or last - timedelta(_DAYS - 1)
        counted = dict(
            db.execute(
                select(UsageMeter.service_id, UsageMeter.customer_id).where(
                    UsageMeter.tenant_id == scope.tenant_id
                )
            )
            .tuples()
            .all()
        )
        known = _known(db, scope.tenant_id, first, last)
        found = sorted(
            (str(one), one, counted.get(one) or known.get(one), one in counted)
            for one in set(counted) | set(known)
        )
        if query.ids:
            found = [row for row in found if row[0] in set(query.ids)]
        return found, first, last

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._services(db, scope, query)[0])

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found, first, last = self._services(db, scope, query)
        if query.after is not None:
            found = [row for row in found if row[0] > query.after]
        shown = found[: query.limit]
        named = customers_by_id(db, scope=scope, ids=[x[2] for x in shown if x[2]])
        rows = []
        for key, service, customer, counted in shown:
            used = (
                used_between(db, scope.tenant_id, service, first, last)
                if counted
                else None
            )
            whole = counted and not unread_days(
                db, scope.tenant_id, service, first, last, now=query.moment
            )
            account = named.get(customer) if customer else None
            state = _NOT_COUNTED if not counted else _NOT_READ
            if whole:
                state = _READ
            rows.append(
                {
                    "id": key,
                    "customer": "" if account is None else account.display_name,
                    "service": key,
                    "bytes": used,
                    "state": state,
                }
            )
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


DATASETS: Final = (
    Dataset(
        code=_DATA,
        label="Use by service in a period",
        permission="usage.usage_day.read",
        reader=_Reader(),
        key="id",
        order=("id",),
        dated=True,
        columns=(
            _column("id", "Id"),
            SourceColumn("customer", label="Customer", private=True),
            _column("service", "Service"),
            _column("bytes", "Used, bytes", ColumnType.INTEGER),
            _column("state", "Was it read"),
        ),
        holds_no_money=True,
    ),
)

# one line for each service, never a total: a total would leave out what was
# not read and pass for all of it
REPORTS: Final = (
    ReportDefinition(
        "usage.use_by_service",
        "Use by service, not read or never counted (network links' bandwidth is "
        "not kept)",
        ReportShape(_DATA, columns=("customer", "service", "bytes", "state")),
    ),
)
