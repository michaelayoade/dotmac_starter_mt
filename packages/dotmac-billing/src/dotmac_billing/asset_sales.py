"""Where sold assets are booked in another system (S9): an application that
invoices without keeping the assets still offers the asset line, so the
proceeds never read as ordinary income. Only where neither assets nor a ledger
is composed (D-829): where one is, the account is asked for as ever."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import has_books
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

#: The point that names a sold asset's account:
#: ``account(db, tenant_id) -> UUID | None`` in a save, and ``account_to_show``
#: of the same while a page is read.
ASSET_SALE_ACCOUNT_POINT: Final = "billing.asset_sale_account"

ASSET_SALES_ELSEWHERE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("billing"),
    key="asset_sales_elsewhere",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Sold assets are booked in another system",
    description="On: an invoice line can be a sold asset although no assets "
    "are kept here. The system that keeps them books it. Counts only where this "
    "application keeps neither assets nor books.",
)
register_specs([ASSET_SALES_ELSEWHERE])


def sells_assets() -> bool:
    """Whether a module here names the account an asset sale books to."""
    try:
        found = active_contributions(ASSET_SALE_ACCOUNT_POINT)
    except ContributionError:
        return False
    return any(getattr(entry, "target", None) is not None for entry in found)


def sold_elsewhere(db: Any, tenant_id: UUID) -> bool:
    if sells_assets() or has_books():
        return False
    return bool(resolve(db, ASSET_SALES_ELSEWHERE, tenant_id=tenant_id))
