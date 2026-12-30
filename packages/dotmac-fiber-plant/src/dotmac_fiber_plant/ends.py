"""Retiring what is no longer there: a day is put on it and it stays.

Nothing is removed, so what happened to it can still be read. What still has
something on it is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_fiber_plant import plant_changes
from dotmac_fiber_plant.models import (
    Cable,
    FiberEvent,
    SplitterPort,
    Strand,
    Structure,
    Termination,
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"fiber_plant.{code}", said)


_ALREADY: Final = _word("refused.retired", "This is already retired")
_FUTURE: Final = _word("refused.retire_day", "That day has not come yet")
_IN_USE: Final = _word("refused.in_use", "Something is still on it")
_ASK: Final = _word(
    "refused.ask_change", "Approval is on: ask for this as a plant change"
)


def retire_record(
    db: Any,
    tenant_id: UUID,
    model: type,
    record_id: Any,
    on: date,
    today: date,
) -> None:
    row = db.scalar(
        select(model)
        .where(model.tenant_id == tenant_id, model.id == record_id)  # type: ignore[attr-defined]
        .with_for_update()
    )
    if row is None or row.retired_on is not None:
        raise ActionRefused(_ALREADY)
    if on > today:
        raise ActionRefused(_FUTURE)
    if _USED[model](db, tenant_id, row):
        raise ActionRefused(_IN_USE)
    row.retired_on = on
    if hasattr(row, "state"):
        row.state = "retired"
    if model is SplitterPort:
        db.add(
            FiberEvent(
                tenant_id=tenant_id,
                aggregate_ref=f"splitter_port:{row.id}",
                event_type="port_retired",
                evidence_ref=on.isoformat(),
                payload={},
                occurred_at=datetime.now(UTC),
            )
        )
    db.flush()


def _retiring(model: type, permission: str) -> Any:
    def retire(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        if plant_changes.approval_on(ctx.db, ctx.tenant_id):
            raise ActionRefused(_ASK)
        on = values["on"]
        on = date.fromisoformat(on) if isinstance(on, str) else on
        retire_record(
            ctx.db,
            ctx.tenant_id,
            model,
            record_id,
            on,
            company_day(ctx.db, ctx.tenant_id, ctx.now),
        )

    return record_kind.action(
        "retire",
        _word("action.retire", "Retire"),
        permission,
        retire,
        ask=(ActionField("on", _word("ask.retired_on", "Retired on"), "date", True),),
        confirm=_word("confirm.retire", "Retire?"),
        refusals=(_ALREADY, _FUTURE, _IN_USE, _ASK),
    )


def _any(db: Any, model: type, tenant_id: UUID, *where: Any) -> bool:
    found = select(model.id).where(model.tenant_id == tenant_id, *where)  # type: ignore[attr-defined]
    return db.scalar(found.limit(1)) is not None


def _point_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(
        db,
        Cable,
        tenant_id,
        Cable.retired_on.is_(None),
        (Cable.start_structure_id == row.id) | (Cable.end_structure_id == row.id),
    ) or _any(
        db,
        SplitterPort,
        tenant_id,
        SplitterPort.retired_on.is_(None),
        SplitterPort.structure_id == row.id,
    )


def _cable_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    strands = select(Strand.id).where(
        Strand.tenant_id == tenant_id, Strand.cable_id == row.id
    )
    return _any(db, Termination, tenant_id, Termination.strand_id.in_(strands))


def _port_used(db: Any, tenant_id: UUID, row: Any) -> bool:
    return _any(db, Termination, tenant_id, Termination.port_ref == str(row.id))


_USED: Final = {
    Structure: _point_used,
    Cable: _cable_used,
    SplitterPort: _port_used,
}
RETIRE_POINT: Final = _retiring(Structure, "fiber_plant.fibre_point.change")
RETIRE_CABLE: Final = _retiring(Cable, "fiber_plant.cable.change")
RETIRE_PORT: Final = _retiring(SplitterPort, "fiber_plant.splitter_port.change")
