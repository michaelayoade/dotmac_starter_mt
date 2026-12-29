"""Tellings stopped by a changed address wait for whoever keeps connections:
in "what waits for me", which no message rule switches off."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import LIMIT, MINE, MyTeam, WorkItem, WorkRows

from dotmac_integration.models import TenantRecordSubscription
from dotmac_integration.telling_address import KEEPS

_CODE: Final = "integration.unconfirmed_tellings"


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    if view != MINE or not holds(KEEPS):
        return []
    found = ctx.db.scalars(
        sa.select(TenantRecordSubscription)
        .where(
            TenantRecordSubscription.tenant_id == ctx.tenant_id,
            TenantRecordSubscription.address_changed_at.is_not(None),
        )
        .order_by(TenantRecordSubscription.address_changed_at)
        .limit(LIMIT)
    )
    return [
        WorkItem(
            source=_CODE,
            record_id=str(row.id),
            title=f"Confirm the new address: {row.record_kind} to {row.new_address}",
            kind="Telling",
            held=MINE,
            href=page_of(str(row.id), kind="record_subscription"),
            since=row.address_changed_at,
        )
        for row in found
    ]


UNCONFIRMED: Final = WorkRows(_CODE, _rows, right=KEEPS)
