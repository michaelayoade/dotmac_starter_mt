"""The ledger accounts fixed assets book on by name (``accounting.held_accounts``)."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import Asset, AssetBook, AssetCategory, AssetDisposal
from dotmac_assets.settings import (
    DISPOSAL_BANK_ACCOUNT,
    DISPOSAL_OWED_ACCOUNT,
    DISPOSAL_SALE_ACCOUNT,
)

_CATEGORY = (
    "asset_account_id",
    "written_off_account_id",
    "expense_account_id",
    "gain_loss_account_id",
    "value_loss_account_id",
    "reserve_account_id",
    "impairment_account_id",
)
_BOOK = (
    "asset_account_id",
    "written_off_account_id",
    "expense_account_id",
    "gain_loss_account_id",
    "impairment_account_id",
)
#: Not yet booked: its money account is still to be used.
_OPEN_DISPOSALS = ("requested", "approved")


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """Categories, the books of assets, open disposals and the three settings.
    Booked months and disposed assets are history."""
    out: dict[str, tuple[str, bool]] = {}

    def hold(account: object, who: str, running: bool) -> None:
        ref = str(account or "").strip().lower()
        if ref and (running or ref not in out):
            out[ref] = (who, running)

    for category in db.scalars(
        select(AssetCategory).where(AssetCategory.tenant_id == tenant_id)
    ):
        for field in _CATEGORY:
            hold(
                getattr(category, field),
                f"the asset category {category.name}",
                category.active,
            )
    books = db.execute(
        select(Asset.name, *(getattr(AssetBook, f) for f in _BOOK))
        .join(
            Asset,
            (Asset.tenant_id == AssetBook.tenant_id) & (Asset.id == AssetBook.asset_id),
        )
        .where(AssetBook.tenant_id == tenant_id, Asset.state != "disposed")
    )
    for name, *accounts in books:
        for account in accounts:
            hold(account, f"the asset {name}", True)
    for account in db.scalars(
        select(AssetDisposal.money_account_id).where(
            AssetDisposal.tenant_id == tenant_id,
            AssetDisposal.money_account_id.is_not(None),
            AssetDisposal.status.in_(_OPEN_DISPOSALS),
        )
    ):
        hold(account, "an open disposal", True)
    for spec in (
        DISPOSAL_BANK_ACCOUNT,
        DISPOSAL_OWED_ACCOUNT,
        DISPOSAL_SALE_ACCOUNT,
    ):
        hold(
            resolve(db, spec, tenant_id=tenant_id),
            f"the asset setting '{spec.label}'",
            True,
        )
    return out
