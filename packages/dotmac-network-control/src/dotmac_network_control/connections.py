"""The connections that are set up, to choose from: one list for every place
that names one.

Whoever carries for this module lists them (``device_connection_ids``: the name
of each to its id); without such a carrier there is none. A place keeps the
name, and offers only connections that can do what it needs."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_network_control.capabilities import SENDING_CAPABILITIES
from dotmac_network_control.models import SendPolicy

#: What a record says of the name it keeps.
SET_UP: Final = "Set up"
NOT_FOUND: Final = "Not found: choose a connection"


def _listing() -> Any:
    from dotmac_network_control.tasks import carrier  # it imports the whole module

    return getattr(carrier(), "device_connection_ids", None)


def set_up(
    db: Session,
    tenant_id: UUID,
    capabilities: tuple[str, ...] = SENDING_CAPABILITIES,
    *,
    every: bool = False,
) -> dict[str, UUID]:
    """The connections that can do any of ``capabilities``; ``every``: all."""
    listed = _listing()
    if listed is None:
        return {}
    groups = [(one,) for one in capabilities] if every else [capabilities]
    found = dict(listed(db, tenant_id, groups[0]))
    for group in groups[1:]:
        also = listed(db, tenant_id, group)
        found = {name: held for name, held in found.items() if name in also}
    return found


def offered(
    db: Session,
    tenant_id: UUID,
    capabilities: tuple[str, ...],
    *,
    every: bool = False,
) -> tuple[tuple[str, str], ...]:
    """The choices of a box or of a setting: each name."""
    names = sorted(set_up(db, tenant_id, capabilities, every=every))
    return tuple((name, name) for name in names)


def said(name: str | None, listed: dict[str, UUID]) -> str:
    """Of a kept name: whether it is one of those listed; nothing for none."""
    if not name:
        return ""
    return SET_UP if name in listed else NOT_FOUND


def of_row(row: SendPolicy, listed: dict[str, UUID]) -> UUID | None:
    """The connection a row of "what may be sent" stands for, or none. Sending
    goes by the row's name, so a chosen connection renamed since is not found."""
    found = listed.get(row.connection)
    return found if row.connection_id in (None, found) else None


def counts(db: Session, row: SendPolicy) -> bool:
    """Whether a row still sends. One that keeps a chosen connection does only
    while the connection of its name is that one. Where nothing lists
    connections none can be renamed, and the row goes by its name."""
    if row.connection_id is None or _listing() is None:
        return True
    return of_row(row, set_up(db, row.tenant_id)) is not None
