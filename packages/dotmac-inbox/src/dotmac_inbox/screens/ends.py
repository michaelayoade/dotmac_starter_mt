"""What refuses the end of a ready answer, naming what holds it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.lists import FieldError, FieldErrors, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_inbox.models import SavedSteps

_USED = T("inbox.refused.answer_used", "Saved steps still answer with it: {what}.")


def ready_answer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if values.get("active") is None or values.get("active"):
        return
    used = ctx.db.scalars(
        sa.select(SavedSteps.name)
        .where(
            SavedSteps.tenant_id == ctx.tenant_id,
            SavedSteps.answer_id == record_id,
            SavedSteps.active.is_(True),
        )
        .order_by(SavedSteps.name)
    ).all()
    if used:
        raise FieldErrors({"active": FieldError(_USED, {"what": ", ".join(used)})})


__all__ = ["ready_answer"]
