"""An asset reported faulty is followed up until it is repaired. Who is asked,
and after how long, is an administrator's, among the escalation policies. Runs
exactly when assets and operational escalations both run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Follower
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_operational_escalations import escalates, follow_escalations

from dotmac_assets.models import Asset

escalates(
    Asset,
    raised_by=("report_faulty",),
    settled_by=("mark_repaired",),
    heard=False,
)


def follow_assets(
    ctx: ListContext, model: type, action: str, record_id: UUID, key: Key
) -> None:
    """Assets only: other kinds are followed by whoever declared them."""
    if model is Asset:
        follow_escalations(ctx, model, action, record_id, key)


module = ModuleManifest(
    code="assets_escalations",
    version="0.1.0",
    joins=("assets", "operational_escalations"),
    effects=("none",),
    followers=(Follower("action", follow_assets),),
)

__all__ = ["module"]
