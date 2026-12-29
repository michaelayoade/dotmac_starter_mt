"""Retiring what is no longer there: a day is put on it and it stays.

Nothing is removed, so what happened to it can still be read. What still has
something on it is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_pon_access.models import Olt, Ont, PonPort


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"pon_access.{code}", said)


_ALREADY: Final = _word("refused.retired", "This is already retired")
_FUTURE: Final = _word("refused.retire_day", "That day has not come yet")
_IN_USE: Final = _word("refused.in_use", "Something is still on it")
_NOT_RETIRED: Final = _word("refused.not_retired", "This is not retired")
_OLT_RETIRED: Final = _word("refused.olt_retired", "Bring its OLT back first")


def _retiring(
    model: type,
    permission: str,
    used: Callable[[Any, UUID, Any], bool],
    cannot_return: Callable[[Any, UUID, Any], LocalizedText | None],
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
        if used(ctx.db, ctx.tenant_id, row):
            raise ActionRefused(_IN_USE)
        row.retired_on = on
        if hasattr(row, "state"):
            row.state = "retired"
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
        if (why := cannot_return(ctx.db, ctx.tenant_id, row)) is not None:
            raise ActionRefused(why)
        row.retired_on = None
        if hasattr(row, "state"):
            row.state = "active"
        ctx.db.flush()

    back = record_kind.action(
        "bring_back",
        _word("action.bring_back", "Bring back"),
        permission,
        bring_back,
        confirm=_word("confirm.bring_back", "Bring it back into use?"),
        refusals=(_NOT_RETIRED, _OLT_RETIRED),
    )
    return record_kind.action(
        "retire",
        _word("action.retire", "Retire"),
        permission,
        retire,
        ask=(ActionField("on", _word("ask.retired_on", "Retired on"), "date", True),),
        confirm=_word("confirm.retire", "Retire?"),
        refusals=(_ALREADY, _FUTURE, _IN_USE),
    ), back


def _any(db: Any, model: type, tenant_id: UUID, *where: Any) -> bool:
    found = select(model.id).where(model.tenant_id == tenant_id, *where)  # type: ignore[attr-defined]
    return db.scalar(found.limit(1)) is not None


def _olt_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(
        db, PonPort, tenant_id, PonPort.olt_id == row.id, PonPort.retired_on.is_(None)
    )


def _port_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(db, Ont, tenant_id, Ont.pon_port_id == row.id, Ont.state != "retired")


def _olt_retired(db: Any, tenant_id: UUID, row: Any) -> LocalizedText | None:
    gone = _any(db, Olt, tenant_id, Olt.id == row.olt_id, Olt.retired_on.is_not(None))
    return _OLT_RETIRED if gone else None


RETIRE_OLT, BRING_BACK_OLT = _retiring(
    Olt, "pon_access.olt.change", _olt_used, lambda db, tenant_id, row: None
)
RETIRE_PON_PORT, BRING_BACK_PON_PORT = _retiring(
    PonPort, "pon_access.pon_port.change", _port_used, _olt_retired
)
