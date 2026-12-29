"""The use pages, and the one action: a correction of a day."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_usage.contracts import Conflict
from dotmac_usage.counting import correct_day
from dotmac_usage.definitions import CORRECT
from dotmac_usage.models import UsageAcceptedMonth, UsageDay, UsageMeter


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"usage.{key}", default)


_REFUSED = _word("refused", "This correction can't be saved")


def _correct(ctx: Any, day_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        correct_day(
            ctx.db,
            tenant_id=ctx.tenant_id,
            day_id=day_id,
            delta_bytes=int(values["bytes"]),
            reason=str(values["why"]),
            actor_ref=ctx.actor_id,
            now=datetime.now(UTC),
        )
    except (Conflict, ValueError):
        raise ActionRefused(_REFUSED) from None


def _counted_now(ctx: Any, day_id: str) -> Mapping[str, str]:
    """The total the form was opened on; a changed day refuses the stale form."""
    total = ctx.db.scalar(
        select(UsageDay.total_bytes).where(
            UsageDay.tenant_id == ctx.tenant_id, UsageDay.id == UUID(str(day_id))
        )
    )
    # the change and its reason are typed
    return {"now_bytes": "" if total is None else str(total), "bytes": "", "why": ""}


DAY = resource(
    UsageDay,
    actions=(
        action(
            "correct",
            _word("correct", "Correct"),
            CORRECT,
            _correct,
            ask=(
                ActionField(
                    "now_bytes",
                    _word("ask.now_bytes", "Counted now, bytes"),
                    "number",
                    value_type="integer",
                ),
                ActionField(
                    "bytes",
                    _word("ask.bytes", "Add or take off, bytes"),
                    "number",
                    required=True,
                    value_type="integer",
                ),
                ActionField(
                    "why", _word("ask.why", "Reason"), "textarea", required=True
                ),
            ),
            now=_counted_now,
            refusals=(_REFUSED,),
        ),
    ),
)
METER = resource(UsageMeter, changes=False)
ACCEPTED = resource(UsageAcceptedMonth, changes=False)
RESOURCES = (DAY, METER, ACCEPTED)

__all__ = ["RESOURCES"]
