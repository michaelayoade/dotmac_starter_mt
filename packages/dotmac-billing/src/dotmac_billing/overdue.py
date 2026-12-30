"""What is overdue, looked at each day: the postpaid invoices whose due day has
passed and that still owe something, with what they owe by age.

It is read, never sent. A prepaid customer owes nothing, so an invoice of a
prepaid account is never in it, also one taken over from an older system. Where
no terms say, it is counted apart as not known.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Final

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
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import text
from sqlalchemy.orm import Session

from dotmac_billing.report_datasets import _OPEN, _S, AGE_BANDS, READ, band

__all__ = ["DATASETS", "MEASURES"]

_DATA: Final = "billing.overdue"

_YES, _UNKNOWN = "yes", "not known"


def _terms(table: str, *, account: bool, then: bool) -> str:
    """One contract type from the terms: the one that stood when the invoice was
    made (``then``), else the first ever recorded."""
    mine = "AND t.billing_account_id = o.billing_account_id" if account else ""
    when = "AND t.effective_from <= o.issued_at" if then else ""
    order = "DESC" if then else "ASC"
    return f"""(SELECT t.contract_type FROM {_S}.{table} t
        WHERE t.tenant_id = :tenant_id {mine} {when}
          AND t.contract_type IS NOT NULL
        ORDER BY t.effective_from {order}, t.recorded_at DESC, t.id DESC LIMIT 1)"""  # noqa: S608


#: The account's own terms, else the company's, at the invoice's day. An invoice
#: taken over from an older system is older than any terms (they can't be dated
#: back): then the first ones. Nothing said at all: empty.
_CONTRACT: Final = "coalesce({})".format(
    ", ".join(
        _terms(table, account=account, then=then)
        for then in (True, False)
        for table, account in (
            ("billing_account_terms_versions", True),
            ("billing_terms_defaults_versions", False),
        )
    )
)


class _Reader:
    """As it stands at the end of the chosen day. The first day of a period is
    not looked at: an old invoice is overdue whenever it was made."""

    def _asked(
        self, scope: TenantScope, query: DatasetQuery
    ) -> tuple[str, dict[str, Any], Any]:
        day = query.period_end or query.moment.astimezone(query.zone).date()
        params: dict[str, Any] = {
            "tenant_id": scope.tenant_id,
            "until": datetime.combine(day + timedelta(1), time(), tzinfo=query.zone),
            # due on the day itself is not late yet
            "due": datetime.combine(day, time(), tzinfo=query.zone),
        }
        # without the part that waits for a certificate
        owed = "o.open_amount - least(o.kept, o.open_amount)"
        inner = (
            f"SELECT o.*, {_CONTRACT} AS contract, {owed} AS chased "  # noqa: S608
            f"FROM ({_OPEN}) o WHERE {owed} > 0 AND o.due_at < :due"
        )
        # a prepaid customer never has a debt; unknown is never called postpaid
        where = ["o.contract IS DISTINCT FROM 'prepaid'"]
        if said := query.filters.get("postpaid"):
            where.append(
                "o.contract = 'postpaid'" if said == _YES else "o.contract IS NULL"
            )
        sql = f"SELECT * FROM ({inner}) o WHERE {' AND '.join(where)}"  # noqa: S608 - literals above; values are bound
        return sql, params, day

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        sql, params, _ = self._asked(scope, query)
        counted = f"SELECT count(*) FROM ({sql}) n"  # noqa: S608 - built above
        return int(db.execute(text(counted), params).scalar_one())

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        sql, params, day = self._asked(scope, query)
        if query.after is not None:
            sql += " AND o.id > :after"
            params["after"] = query.after
        params["most"] = query.limit + 1
        found = db.execute(text(sql + " ORDER BY o.id LIMIT :most"), params).all()
        said = str(resolve(db, AGE_BANDS, tenant_id=scope.tenant_id))
        ends = sorted({int(x) for x in said.split(",") if x.strip()}) or [30]
        rows = [
            {
                "id": str(row.id),
                "at": row.due_at,
                "record_kind": "billing_invoice",
                "record": str(row.id),
                "open": row.chased,
                "currency": row.currency,
                "age": band(
                    (day - row.due_at.astimezone(query.zone).date()).days, ends
                ),
                "postpaid": _YES if row.contract == "postpaid" else _UNKNOWN,
            }
            for row in found[: query.limit]
        ]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


DATASETS: Final = (
    Dataset(
        code=_DATA,
        label="Overdue invoices",
        permission=READ,
        # the list behind a figure too long to add up is taken as a file
        export_permission="billing.invoice.export",
        reader=_Reader(),
        key="id",
        order=("id",),
        dated=True,
        columns=(
            _column("id", "Id"),
            _column("at", "Due", ColumnType.DATETIME),
            _column("record_kind", "Kind"),
            _column("record", "Invoice"),
            _column("open", "Open", ColumnType.MONEY),
            _column("currency", "Currency"),
            _column("age", "Days late"),
            _column("postpaid", "Paid after use"),
        ),
        filters=(SourceFilter("postpaid", values=(_YES, _UNKNOWN), reads=()),),
        currencies={"open": "currency"},
    ),
)


def _measure(code: str, label: str, meaning: str, postpaid: str) -> Measure:
    return Measure(
        f"billing.{code}",
        label,
        meaning,
        _DATA,
        "sum",
        "money",
        False,
        value="open",
        currency="currency",
        person="",
        team="",
        where={"postpaid": postpaid},
        split_by=("age",),
        standing=True,
    )


MEASURES: Final = (
    _measure(
        "overdue",
        "Overdue",
        "What postpaid invoices whose due day has passed still owe at the end of "
        "the day, and how many there are; by days since the due day.",
        _YES,
    ),
    _measure(
        "overdue_not_known",
        "Past due, not known whether postpaid",
        "Invoices past their due day with something open, of accounts for which "
        "no terms say whether they pay after use. Not counted as overdue.",
        _UNKNOWN,
    ),
)
