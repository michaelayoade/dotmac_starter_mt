"""What assets says is still open before a month closes."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.books import written_off_states
from dotmac_assets.models import Asset, AssetBook
from dotmac_assets.settings import SETTINGS_DOMAIN

MONTH_WRITE_OFF: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="month_write_off",
    value_type=SettingValueType.string,
    default="warn",
    label="Write-off not booked at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
register_specs([MONTH_WRITE_OFF])


class _WriteOff:
    code = "asset_write_off"
    label = "Write-off not booked for the month"
    right = "assets.write_off.read"
    level = MONTH_WRITE_OFF

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """One line per currency whose assets still have this month to write off."""
        states = written_off_states(db, tenant_id)
        rows = db.execute(
            select(AssetBook.currency_code, Asset.state)
            .join(
                Asset,
                (Asset.tenant_id == AssetBook.tenant_id)
                & (Asset.id == AssetBook.asset_id),
            )
            .where(
                AssetBook.tenant_id == tenant_id,
                # the ledger's only: another book doesn't hold up the month
                AssetBook.book_kind_id.is_(None),
                AssetBook.status == "active",
                AssetBook.start_on <= last,
                AssetBook.written_through < first,
                AssetBook.months_taken < AssetBook.months,
                AssetBook.cost - AssetBook.written_off > AssetBook.residual_value,
            )
        )
        due = Counter(row.currency_code for row in rows if str(row.state) in states)
        return [
            (f"Write-off not booked: {count} assets in {currency}", "", "")
            for currency, count in sorted(due.items())
        ]


MONTH_ITEMS: Final = Partner("asset_write_off", _WriteOff())
