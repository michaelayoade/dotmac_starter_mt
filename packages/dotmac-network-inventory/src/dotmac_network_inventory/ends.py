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
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldError,
    FieldErrors,
    ListContext,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_network_inventory.models import Node, Port, Site, Vlan, VlanAttachment


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_inventory.{code}", said)


_ALREADY: Final = _word("refused.retired", "This is already retired")
_FUTURE: Final = _word("refused.retire_day", "That day has not come yet")
_IN_USE: Final = _word("refused.in_use", "Something is still on it")


def _retiring(
    model: type, permission: str, used: Callable[[Any, UUID, Any], bool]
) -> Any:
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

    return record_kind.action(
        "retire",
        _word("action.retire", "Retire"),
        permission,
        retire,
        ask=(ActionField("on", _word("ask.retired_on", "Retired on"), "date", True),),
        confirm=_word("confirm.retire", "Retire?"),
        refusals=(_ALREADY, _FUTURE, _IN_USE),
    )


def _any(db: Any, model: type, tenant_id: UUID, *where: Any) -> bool:
    found = select(model.id).where(model.tenant_id == tenant_id, *where)  # type: ignore[attr-defined]
    return db.scalar(found.limit(1)) is not None


def _site_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(db, Node, tenant_id, Node.site_id == row.id, Node.archived_at.is_(None))


#: Its entries' ``ask(db, tenant_id, port_id)`` says what still uses the port,
#: or "".
PORT_USE: Final = "network_inventory.port_use"
_USED_BY: Final = _word("refused.port_used", "Still used by {what}")


def _port_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    for entry in active_contributions(PORT_USE):
        if what := entry.ask(db, tenant_id, row.id):  # type: ignore[attr-defined]
            raise FieldErrors({"on": FieldError(_USED_BY, {"what": what})})
    return _any(db, VlanAttachment, tenant_id, VlanAttachment.port_id == row.id)


def _vlan_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(db, VlanAttachment, tenant_id, VlanAttachment.vlan_id == row.id)


RETIRE_SITE: Final = _retiring(
    Site, "network_inventory.network_site.change", _site_used
)
RETIRE_PORT: Final = _retiring(Port, "network_inventory.device_port.change", _port_used)
RETIRE_VLAN: Final = _retiring(Vlan, "network_inventory.vlan.change", _vlan_used)
