"""What payables says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables.match import AREA
from dotmac_payables.records import FREE_STANDINGS, SupplierBill, SupplierVisit

MONTH_BILLS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="month_bills_not_booked",
    value_type=SettingValueType.string,
    default="warn",
    label="Supplier bills not booked at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_BILLS])


class _Bills:
    code = "payables_bills"
    label = "Supplier bills not booked"
    right = "payables.supplier_bill.read"
    level = MONTH_BILLS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Bills dated up to the month's last day and still to be booked."""
        rows = db.scalars(
            select(SupplierBill)
            .where(
                SupplierBill.tenant_id == tenant_id,
                SupplierBill.status.in_(("draft", "waiting")),
                SupplierBill.billed_on <= last,
            )
            .order_by(SupplierBill.billed_on)
        )
        return [
            (f"Bill {x.number} is not booked", "payables.supplier_bill", str(x.id))
            for x in rows
        ]


MONTH_ITEMS: Final = Partner("payables_bills", _Bills())


MONTH_VISITS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="month_visits_not_billed",
    value_type=SettingValueType.string,
    default="nothing",
    label="Approved visits not billed at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_VISITS])


class _Visits:
    code = "payables_visits"
    label = "Approved visits not billed"
    right = "payables.supplier_visit.read"
    level = MONTH_VISITS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        rows = db.scalars(
            select(SupplierVisit)
            .where(
                SupplierVisit.tenant_id == tenant_id,
                SupplierVisit.standing.in_(FREE_STANDINGS),
                SupplierVisit.visit_day <= last,
            )
            .order_by(SupplierVisit.visit_day)
        )
        return [
            (
                f"Visit {x.visit_number}: {x.approved:.2f} {x.currency_code} "
                "approved, not billed",
                "payables.supplier_visit",
                str(x.id),
            )
            for x in rows
        ]


VISIT_MONTH_ITEMS: Final = Partner("payables_visits", _Visits())
