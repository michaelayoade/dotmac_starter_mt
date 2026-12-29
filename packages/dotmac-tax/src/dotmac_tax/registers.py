"""The tax register of what was filed, and what each period comes to.

Both are worked out at the moment of asking and write nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetPage, DatasetQuery
from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.charged import taking_back
from dotmac_tax.held import held_tax
from dotmac_tax.models import (
    StatutoryReport,
    StatutoryReportDefinition,
    TaxCode,
    TaxDetermination,
    TaxFilingObligation,
    TaxPayment,
    TaxReturn,
    TaxReturnLine,
)
from dotmac_tax.periods import incomplete

_FILED = ("filed", "accepted")
_SIDES = {
    "input": "On what we bought",
    "output": "On what we sold",
    "withholding": "We withheld",
    "liability": "We owe",
}


class Rows:
    """A list worked out whole, then handed over page by page."""

    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        raise NotImplementedError

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        rows = self._all(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if str(row["id"]) > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, str(shown[-1]["id"]) if more else None)


def _numbered(found: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    return [{"id": f"{number:07d}", **row} for number, row in enumerate(found)]


class Filed(Rows):
    """One row per tax of one document in a filed return."""

    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        wanted: list[Any] = [
            TaxReturnLine.tenant_id == scope.tenant_id,
            TaxReturn.status.in_(_FILED),
        ]
        if query.period_start:
            wanted.append(TaxDetermination.occurred_on >= query.period_start)
        if query.period_end:
            wanted.append(TaxDetermination.occurred_on <= query.period_end)
        found = db.execute(
            select(TaxDetermination, TaxCode, TaxFilingObligation, TaxReturn)
            .select_from(TaxReturnLine)
            .join(TaxReturn, TaxReturn.id == TaxReturnLine.return_id)
            .join(
                TaxFilingObligation,
                TaxFilingObligation.id == TaxReturn.obligation_id,
            )
            .join(
                TaxDetermination,
                (
                    TaxDetermination.determination_set_id
                    == TaxReturnLine.determination_set_id
                )
                & (TaxDetermination.tax_code_id == TaxReturnLine.tax_code_id),
            )
            .join(TaxCode, TaxCode.id == TaxDetermination.tax_code_id)
            .where(*wanted)
            .order_by(TaxDetermination.occurred_on, TaxDetermination.id)
        ).all()
        less = taking_back(db, scope.tenant_id)

        def signed(line: Any, value: Any) -> Any:
            return -value if line.determination_set_id in less else value

        return _numbered(
            [
                {
                    "date": line.occurred_on,
                    "tax": code.name,
                    "kind": code.tax_kind_code,
                    "side": _SIDES.get(line.transaction_side, line.transaction_side),
                    "document": line.source_ref,
                    "counterparty": line.counterparty_ref or "",
                    "base": signed(line, line.base_amount),
                    "amount": signed(line, line.tax_amount),
                    "currency": line.currency_code,
                    "period": f"{filing.period_start} to {filing.period_end}",
                    "filed_as": filed.filing_reference or "",
                    "brought_forward": "Yes"
                    if line.occurred_on < filing.period_start
                    else "",
                    "held": None,
                }
                for line, code, filing, filed in found
            ]
            + _held(db, scope, query)
        )


def _held(db: Session, scope: TenantScope, query: DatasetQuery) -> list[dict]:
    """Held tax, bill by bill: only in its own column, so in no tax total."""
    found = [
        item
        for item in held_tax(db, scope.tenant_id)
        if (not query.period_start or item.day >= query.period_start)
        and (not query.period_end or item.day <= query.period_end)
    ]
    if not found:
        return []
    codes = {
        row.id: row
        for row in db.scalars(
            select(TaxCode).where(TaxCode.tenant_id == scope.tenant_id)
        )
    }
    return [
        {
            "date": item.day,
            "tax": codes[item.tax_code_id].name,
            "kind": codes[item.tax_code_id].tax_kind_code,
            "side": "Not in a return yet",
            "document": item.source_ref,
            "counterparty": item.counterparty_ref,
            "base": None,
            "amount": None,
            "currency": item.tax.currency.code,
            "period": "",
            "filed_as": "",
            "brought_forward": "",
            "held": item.tax.amount,
        }
        for item in sorted(found, key=lambda item: (item.day, item.source_ref))
    ]


class Liability(Rows):
    """One row per filing period: what it comes to and whether it is late."""

    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        wanted: list[Any] = [TaxFilingObligation.tenant_id == scope.tenant_id]
        if query.period_start:
            wanted.append(TaxFilingObligation.period_end >= query.period_start)
        if query.period_end:
            wanted.append(TaxFilingObligation.period_start <= query.period_end)
        periods = db.execute(
            select(TaxFilingObligation, StatutoryReportDefinition)
            .join(
                StatutoryReportDefinition,
                StatutoryReportDefinition.id == TaxFilingObligation.definition_id,
            )
            .where(*wanted)
            .order_by(TaxFilingObligation.due_on, TaxFilingObligation.id)
        ).all()
        latest: dict[Any, Any] = {}
        standing: dict[Any, Any] = {}
        for filed, report in db.execute(
            select(TaxReturn, StatutoryReport)
            .join(StatutoryReport, StatutoryReport.id == TaxReturn.report_id)
            .where(
                TaxReturn.tenant_id == scope.tenant_id,
                TaxReturn.status != "superseded",
            )
            .order_by(TaxReturn.created_at)
        ).all():
            latest[report.obligation_id] = filed
            if filed.status in _FILED:
                standing[report.obligation_id] = filed
        today = company_day(db, scope.tenant_id, datetime.now(UTC))
        paid: dict[Any, Any] = {}
        for period_id, amount in db.execute(
            select(TaxPayment.obligation_id, TaxPayment.tax_amount).where(
                TaxPayment.tenant_id == scope.tenant_id,
                TaxPayment.status == "recorded",
            )
        ).all():
            paid[period_id] = paid.get(period_id, 0) + amount
        out = []
        for filing, definition in periods:
            # what was filed stands until a new version of it is filed
            filed = standing.get(filing.id) or latest.get(filing.id)
            done = filed is not None and filed.status in _FILED
            payment, amount, difference = "", None, None
            if done and (filed.payable_amount > 0 or filing.id in paid):
                amount = paid.get(filing.id, 0)
                difference = amount - filed.payable_amount
                payment = "Paid"
                if difference:
                    payment = "Part paid" if amount else "Not paid"
                    if difference > 0:
                        payment = "Paid too much"
            state = "No return"
            if filed is not None:
                state = filed.status.title()
                if done and not filed.payable_amount:
                    state += ", nil"
                if latest.get(filing.id) is not filed:
                    state += ", new version under way"
            out.append(
                {
                    "return": definition.name,
                    "from": filing.period_start,
                    "to": filing.period_end,
                    "due": filing.due_on,
                    "state": state,
                    "payment": payment,
                    "paid": amount,
                    "difference": difference,
                    "amount": None if filed is None else filed.payable_amount,
                    "currency": definition.currency_code,
                    "late_days": 0
                    if done and not (difference and difference < 0)
                    else max((today - filing.due_on).days, 0),
                }
            )
        # a layout nobody finished has no periods: it is shown, not left out
        for definition in db.scalars(
            select(StatutoryReportDefinition)
            .where(
                StatutoryReportDefinition.tenant_id == scope.tenant_id,
                StatutoryReportDefinition.status == "active",
            )
            .order_by(StatutoryReportDefinition.name)
        ):
            if incomplete(definition):
                out.append(
                    {
                        "return": definition.name,
                        "from": None,
                        "to": None,
                        "due": None,
                        "state": "No periods: say how often and the days to pay",
                        "payment": "",
                        "paid": None,
                        "difference": None,
                        "amount": None,
                        "currency": definition.currency_code,
                        "late_days": 0,
                    }
                )
        return _numbered(out)


__all__ = ["Filed", "Liability", "Rows"]
