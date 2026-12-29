"""What making a record is where it is more than filling its row: the new-record
form, the API and an import all come here."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_assets.books import prepare_write_off_run
from dotmac_assets.contracts import (
    AssetCreate,
    DisposalMethod,
    DisposalRequest,
    MaintenanceKind,
    MaintenanceSchedule,
)
from dotmac_assets.service import (
    create_asset,
    request_disposal,
    schedule_maintenance,
)
from dotmac_assets.settings import (
    DISPOSAL_BANK_ACCOUNT,
    DISPOSAL_OWED_ACCOUNT,
    DISPOSAL_SALE_ACCOUNT,
)

#: Where a disposal's money goes, by the accounts an administrator set.
_INTO = {
    "bank": DISPOSAL_BANK_ACCOUNT,
    "owed": DISPOSAL_OWED_ACCOUNT,
    "sale": DISPOSAL_SALE_ACCOUNT,
}
INTO_LABEL = LocalizedText("assets.disposal.into", "The money goes to")
INTO_BANK = LocalizedText("assets.disposal.into.bank", "The bank")
INTO_OWED = LocalizedText("assets.disposal.into.owed", "Owed to us")
INTO_SALE = LocalizedText("assets.disposal.into.sale", "Sold on an invoice")
INTO = ActionField(
    "into",
    INTO_LABEL,
    kind="select",
    options=(("bank", INTO_BANK), ("owed", INTO_OWED), ("sale", INTO_SALE)),
)


def ask_disposal(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    account = None
    if into := _INTO.get(str(values.get("into") or "")):
        said = resolve(ctx.db, into, tenant_id=ctx.tenant_id)
        if not said:
            raise BadRequestError("Set the account in the asset settings first.")
        account = UUID(said)
    method = values["method"]
    row = request_disposal(
        ctx.db,
        tenant_id=ctx.tenant_id,
        request=DisposalRequest(
            asset_id=UUID(str(values["asset_id"])),
            method=DisposalMethod(str(getattr(method, "value", method))),
            requested_on=values["requested_on"],
            reason=str(values.get("disposal_reason") or ""),
            proceeds=Decimal(values.get("proceeds") or 0),
            selling_costs=Decimal(values.get("selling_costs") or 0),
            money_account_id=account,
            recipient_ref=values.get("recipient_ref") or None,
            invoice_ref=values.get("invoice_ref") or None,
        ),
    )
    return row.id


def new_asset(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    row = create_asset(
        ctx.db,
        tenant_id=ctx.tenant_id,
        request=AssetCreate(
            code="",  # the series gives it
            name=str(values.get("name") or ""),
            kind=str(values.get("kind") or ""),
            serial_number=values.get("serial_number") or None,
            tag=values.get("tag") or None,
            acquired_on=values.get("acquired_on"),
            actor_id=UUID(ctx.actor_id),
        ),
    )
    return row.id


def plan_maintenance(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    kind = values["kind"]
    row = schedule_maintenance(
        ctx.db,
        tenant_id=ctx.tenant_id,
        request=MaintenanceSchedule(
            asset_id=UUID(str(values["asset_id"])),
            kind=MaintenanceKind(str(getattr(kind, "value", kind))),
            summary=str(values.get("summary") or ""),
            scheduled_for=values["scheduled_for"],
            description=values.get("description") or None,
            actor_id=UUID(ctx.actor_id),
        ),
    )
    return row.id


def prepare_run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    row = prepare_write_off_run(
        ctx.db,
        tenant_id=ctx.tenant_id,
        month=values["month"],
        currency=str(values.get("currency_code") or "").strip().upper(),
        actor_id=UUID(ctx.actor_id),
        book_kind_id=values.get("book_kind_id") or None,
    )
    return row.id
