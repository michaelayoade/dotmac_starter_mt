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

from dotmac_network_control.models import DevicePreset, OltProfile


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_control.{code}", said)


_ALREADY: Final = _word("refused.retired", "This is already retired")
_NOT_RETIRED: Final = _word("refused.not_retired", "This is not retired")
_BUSY: Final = _word(
    "refused.preset_busy", "Its devices are being looked for or changed"
)


def _retiring(
    model: type, permission: str, used: Any, refusals: tuple
) -> tuple[Any, Any]:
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

    def bring_back(
        ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
    ) -> None:
        row = ctx.db.scalar(
            select(model)
            .where(model.tenant_id == ctx.tenant_id, model.id == record_id)  # type: ignore[attr-defined]
            .with_for_update()
        )
        if row is None or row.retired_on is None:
            raise ActionRefused(_NOT_RETIRED)
        row.retired_on = None
        ctx.db.flush()

    back = record_kind.action(
        "bring_back",
        _word("action.bring_back", "Bring back"),
        permission,
        bring_back,
        confirm=_word("confirm.bring_back", "Bring it back into use?"),
        refusals=(_NOT_RETIRED,),
    )
    return record_kind.action(
        "retire",
        _word("action.retire", "Retire"),
        permission,
        retire,
        ask=(ActionField("on", _word("ask.retired_on", "Retired on"), "date", True),),
        confirm=_word("confirm.retire", "Retire?"),
        refusals=(_ALREADY, _FUTURE, *refusals),
    ), back


_FUTURE: Final = _word("refused.retire_day", "That day has not come yet")


def _preset_used(db: Any, tenant_id: UUID, row: Any) -> LocalizedText | None:
    return _BUSY if row.state in ("finding", "applying") else None


def _nothing(db: Any, tenant_id: UUID, row: Any) -> None:
    return None  # its numbers were copied into what was wished; nothing holds it


RETIRE_PRESET, BRING_BACK_PRESET = _retiring(
    DevicePreset, "network_control.device_preset.change", _preset_used, (_BUSY,)
)
RETIRE_OLT_PROFILE, BRING_BACK_OLT_PROFILE = _retiring(
    OltProfile, "network_control.olt_profile.change", _nothing, ()
)
