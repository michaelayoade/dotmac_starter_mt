"""Which cable end a PON port runs to, chosen from the ends that are there."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_pon_access.models import PonPort

#: Its entry's target has ``end_of(db, tenant_id, id)``.
FIBRE_ENDS: Final = "pon_access.fibre_ends"


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"pon_access.{code}", said)


_NO_RECORDS: Final = _word("refused.no_fibre", "There are no fibre records here")
_NO_END: Final = _word("refused.no_fibre_end", "That cable end is not there")
_TAKEN: Final = _word("refused.fibre_end_taken", "Another PON port runs to that end")


def _ends() -> Any:
    try:
        entries = active_contributions(FIBRE_ENDS)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def no_such_end(db: Any, tenant_id: UUID, ref: str | None) -> bool:
    """A cable end is named, the fibre records are here and none is called so.
    Without them, or with no name, there is nothing to compare with."""
    ends = _ends()
    if ends is None or not (ref or "").strip():
        return False
    return not ends.named(db, tenant_id, ref)


def set_fibre_end(db: Any, tenant_id: UUID, port_id: UUID, end_id: UUID) -> None:
    ends = _ends()
    if ends is None:
        raise ActionRefused(_NO_RECORDS)
    name = ends.end_of(db, tenant_id, end_id)
    if name is None:
        raise ActionRefused(_NO_END)
    port = db.scalar(
        select(PonPort)
        .where(PonPort.tenant_id == tenant_id, PonPort.id == port_id)
        .with_for_update()
    )
    other = db.scalar(
        select(PonPort.id)
        .where(
            PonPort.tenant_id == tenant_id,
            PonPort.fibre_end_id == end_id,
            PonPort.id != port_id,
            PonPort.retired_on.is_(None),
        )
        .limit(1)
    )
    if port is None or other is not None:
        raise ActionRefused(_TAKEN if other is not None else _NO_END)
    port.fibre_end_id, port.fiber_endpoint_ref = end_id, name
    db.flush()


def _set(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    set_fibre_end(ctx.db, ctx.tenant_id, record_id, UUID(str(values["end"])))


SET_FIBRE_END: Final = record_kind.action(
    "set_fibre_end",
    _word("action.set_fibre_end", "Set cable end"),
    "pon_access.pon_port.change",
    _set,
    ask=(
        ActionField(
            "end",
            _word("ask.fibre_end", "Cable end"),
            "record",
            True,
            record="strand_end",
        ),
    ),
    refusals=(_NO_RECORDS, _NO_END, _TAKEN),
    when=lambda ctx: _ends() is not None,
)
