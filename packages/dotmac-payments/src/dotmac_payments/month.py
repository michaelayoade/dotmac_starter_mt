"""What payments says is still open before a month closes: money that left by a
reference and is not yet on the record it paid."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_payments.models import PaymentReference

MONTH_REFERENCES: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="month_unbooked_reference",
    value_type=SettingValueType("string"),
    default="warn",
    label="A paid payment reference not booked at month close",
    description="nothing, warn, or block: the month does not close with it.",
    allowed={"nothing", "warn", "block"},
)
register_specs((MONTH_REFERENCES,))


class _Unbooked:
    code = "payments_unbooked_reference"
    label = "Government payments paid and not booked"
    right = "payments.reference.read"
    level = MONTH_REFERENCES

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Paid up to the month's last day, earlier months too."""
        rows = db.scalars(
            select(PaymentReference)
            .where(
                PaymentReference.tenant_id == tenant_id,
                PaymentReference.status == "paid",
                PaymentReference.booked_at.is_(None),
                # no day known: exactly the one nobody booked
                or_(
                    PaymentReference.paid_on.is_(None),
                    PaymentReference.paid_on <= last,
                ),
            )
            .order_by(PaymentReference.paid_on)
        )
        # no record id: a subject's rows are shown only to who may see it
        return [
            (
                f"{x.amount} {x.currency_code} paid, "
                f"{x.paid_on.isoformat() if x.paid_on else 'no day known'}, "
                "is not booked",
                "",
                "",
            )
            for x in rows
        ]


MONTH_ITEMS: Final = Partner("payments_unbooked_reference", _Unbooked())
