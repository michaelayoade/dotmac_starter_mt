"""Composed beside the staff directory and assets: what a leaver still holds is
listed with what they owe and with what stands on them, until it is taken back
or passed on. Nothing is taken from pay."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_people import HANDOVER, LEAVER_DUES, HandoverSource, LeaverDues
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import Asset

_GONE = T("people.handover.gone", "This is not theirs any more")


def _rows(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[UUID, str, str]]:
    return [
        (row.id, row.name, row.code)
        for row in db.execute(
            select(Asset.id, Asset.name, Asset.code)
            .where(Asset.tenant_id == tenant_id, Asset.custodian_id == person)
            .order_by(Asset.code)
        )
    ]


def held(ctx: ListContext, person: UUID) -> list[str]:
    return [
        f"Still holds: {name} ({code})"
        for _, name, code in _rows(ctx.db, ctx.tenant_id, person)
    ]


def _items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    return [
        (str(key), f"{name} ({code})")
        for key, name, code in _rows(db, tenant_id, person)
    ]


def _give(ctx: ListContext, key: str, leaver: UUID, to: UUID) -> None:
    """Who takes it back is chosen; the asset's own hand-out does the rest."""
    asset = ctx.db.get(Asset, UUID(key))
    if (
        asset is None
        or asset.tenant_id != ctx.tenant_id
        or asset.custodian_id != leaver
    ):
        raise ActionRefused(_GONE)
    now = datetime.now(UTC)
    carry_out(
        ctx,
        Asset,
        "hand_out",
        asset.id,
        key=Key(
            "form",
            f"{ctx.key or f'{now:%Y%m%d%H%M%S}'}:handover:{asset.id}:{to}",
        ),
        values={"holder": str(to), "on": company_day(ctx.db, ctx.tenant_id, now)},
    )


module = ModuleManifest(
    code="people_assets",
    version="0.1.0",
    joins=("people", "assets"),
    effects=("none",),
    contributions=(
        Contribution(LEAVER_DUES, LeaverDues("assets", held)),
        Contribution(
            HANDOVER,
            HandoverSource("assets", "Assets", "assets.asset.use", _items, _give),
        ),
    ),
)

__all__ = ["module"]
