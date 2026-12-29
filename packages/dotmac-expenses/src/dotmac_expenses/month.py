"""What expenses says is still open before a month closes."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from dotmac_expenses.card_settings import MONTH_CARD_LATE, MONTH_CARD_LINES
from dotmac_expenses.cards import still_open
from dotmac_expenses.claim_records import ClaimReceived, ClaimSent, ReceivedState
from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.models import CardLine, ClaimLiability, ExpenseClaim

MONTH_CLAIMS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("expenses"),
    key="month_claims",
    value_type=SettingValueType.string,
    default="warn",
    label="A claim not decided or not booked at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_CLAIMS])


class _Claims:
    code = "expense_claims"
    label = "Claims not decided or not booked"
    right = "expenses.claims.read"
    level = MONTH_CLAIMS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Handed in and dated up to the month's last day, earlier ones too."""
        booked = exists().where(
            ClaimLiability.tenant_id == ExpenseClaim.tenant_id,
            ClaimLiability.claim_id == ExpenseClaim.id,
        )
        rows = db.scalars(
            select(ExpenseClaim)
            .where(
                ExpenseClaim.tenant_id == tenant_id,
                ExpenseClaim.claim_date <= last,
                or_(
                    ExpenseClaim.status == ClaimStatus.SUBMITTED,
                    and_(
                        ExpenseClaim.status == ClaimStatus.APPROVED,
                        ExpenseClaim.total_approved_amount > 0,
                        ~booked,
                        # what another application pays is booked there
                        ~exists().where(
                            ClaimSent.tenant_id == ExpenseClaim.tenant_id,
                            ClaimSent.id == ExpenseClaim.id,
                        ),
                    ),
                ),
            )
            .order_by(ExpenseClaim.claim_date, ExpenseClaim.reference)
        )
        # received and no claim of ours yet: its cost is not decided either
        waiting = db.scalars(
            select(ClaimReceived)
            .where(
                ClaimReceived.tenant_id == tenant_id,
                ClaimReceived.claim_day <= last,
                ClaimReceived.standing == ReceivedState.WAITING,
            )
            .order_by(ClaimReceived.claim_day, ClaimReceived.number)
        )
        return [
            (
                f"{x.number} from {x.application}: received, not handed in",
                "expenses.expense_claim_received",
                str(x.id),
            )
            for x in waiting
        ] + [
            (
                f"{x.reference}: "
                + (
                    "not decided yet"
                    if x.status == ClaimStatus.SUBMITTED
                    else "approved, not booked"
                ),
                "expenses.expense_claim",
                str(x.id),
            )
            for x in rows
        ]


MONTH_ITEMS: Final = Partner("expense_claims", _Claims())


_OPEN: Final = {"disputed": "disputed", "to_explain": "not explained"}


class _CardLines:
    code = "expense_card_lines"
    label = "Card lines not settled"
    right = "expenses.card_line.read"
    level = MONTH_CARD_LINES

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Dated up to the month's last day, earlier months too."""
        rows = db.scalars(
            select(CardLine)
            .where(
                CardLine.tenant_id == tenant_id,
                CardLine.day <= last,
                still_open(),
            )
            .order_by(CardLine.day, CardLine.id)
        )
        return [
            (
                f"{x.day} {x.booked_currency} {x.booked_amount:,.2f} {x.merchant}: "
                + _OPEN.get(x.status, "its claim or debt is not approved yet"),
                "expenses.card_line",
                str(x.id),
            )
            for x in rows
        ]


CARD_MONTH_ITEMS: Final = Partner("expense_card_lines", _CardLines())


class _LateCardLines:
    code = "expense_card_lines_late"
    label = "Card lines of this month booked later"
    right = "expenses.card_line.read"
    level = MONTH_CARD_LATE

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        rows = db.scalars(
            select(CardLine)
            .where(
                CardLine.tenant_id == tenant_id,
                CardLine.day.between(first, last),
                CardLine.booked_day > last,
                CardLine.status != "removed",
            )
            .order_by(CardLine.day, CardLine.id)
        )
        return [
            (
                f"{x.day} {x.booked_currency} {x.booked_amount:,.2f} {x.merchant}: "
                f"booked on {x.booked_day}",
                "expenses.card_line",
                str(x.id),
            )
            for x in rows
        ]


CARD_LATE_MONTH_ITEMS: Final = Partner("expense_card_lines_late", _LateCardLines())
