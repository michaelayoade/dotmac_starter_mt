"""Retiring what is no longer there: a day is put on it and it stays. What is
still in use is refused and named."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_network_access import settings
from dotmac_network_access.contracts import SessionState
from dotmac_network_access.models import AccessSession, NasAttachment
from dotmac_network_access.online import stopped_elsewhere


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_access.{code}", said)


_ALREADY: Final = _word("refused.retired", "This is already retired")
_SESSIONS: Final = _word("refused.nas_sessions", "Sessions are still running on it")


def _retiring(model: type, permission: str, used: Any, refusals: tuple) -> Any:
    def retire(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = ctx.db.scalar(
            select(model)
            .where(model.tenant_id == ctx.tenant_id, model.id == record_id)  # type: ignore[attr-defined]
            .with_for_update()
        )
        if row is None or row.retired_on is not None:
            raise ActionRefused(_ALREADY)
        on = values["on"]
        on = date.fromisoformat(on) if isinstance(on, str) else on
        if on > company_day(ctx.db, ctx.tenant_id, ctx.now):
            raise ActionRefused(_FUTURE)
        if (why := used(ctx.db, ctx.tenant_id, row)) is not None:
            raise ActionRefused(why)
        row.retired_on = on
        ctx.db.flush()

    return record_kind.action(
        "retire",
        _word("action.retire", "Retire"),
        permission,
        retire,
        ask=(ActionField("on", _word("ask.retired_on", "Retired on"), "date", True),),
        confirm=_word("confirm.retire", "Retire?"),
        refusals=(_ALREADY, _FUTURE, *refusals),
    )


_FUTURE: Final = _word("refused.retire_day", "That day has not come yet")


def _used(db: Any, tenant_id: UUID, row: Any) -> LocalizedText | None:
    running = db.scalar(
        select(AccessSession.id)
        .where(
            AccessSession.tenant_id == tenant_id,
            AccessSession.nas_ref == row.nas_ref,
            AccessSession.state == SessionState.ACTIVE.value,
            ~stopped_elsewhere(settings.same_start_seconds(db, tenant_id)),
        )
        .limit(1)
    )
    return _SESSIONS if running is not None else None


RETIRE_NAS: Final = _retiring(
    NasAttachment, "network_access.access_nas.change", _used, (_SESSIONS,)
)
