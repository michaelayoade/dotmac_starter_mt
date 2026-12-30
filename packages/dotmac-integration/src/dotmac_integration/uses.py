"""What still needs a connection, said by whoever holds it.

A module that keeps a connection's id beside something unfinished says so here.
It is asked before the account of a connection is exchanged and before one is
retired, also while the module is switched off: silence would mean "nothing".
It only reads. A holder answers plain tuples ``(words, count, holds)``,
so that it imports nothing from here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    ContributionError,
    ExtensionPoint,
    Partner,
    active_contributions,
)

USES_POINT: Final = "integration.connection_uses"


@dataclass(frozen=True, slots=True)
class Use:
    #: What is unfinished, in words that follow the number.
    words: str
    count: int
    #: "account": it can only be asked about at the account it was begun on,
    #: so neither its keys nor its settings are exchanged while any is left.
    #: "place": it lies where the settings say, so those stay; a key may be
    #: replaced. "": it holds nothing.
    holds: str = ""


class Holder(Protocol):
    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]: ...


USES_EXTENSION_POINT: Final = ExtensionPoint(
    USES_POINT,
    Partner,
    absent=Absence.STILL_ASKED,
    # fixed words and counts of what still hangs on one connection
    asks=(Ask("uses", when="save", shown="asker:integration.connector_installation"),),
)


def of(db: Any, tenant_id: UUID, connection_id: UUID) -> list[Use]:
    """Everything unfinished on one connection; what is zero is left out."""
    try:
        entries = active_contributions(USES_POINT)
    except ContributionError:
        return []
    return [
        Use(words, count, holds)
        for entry in entries
        if isinstance(entry, Partner)
        for words, count, holds in entry.target.uses(db, tenant_id, connection_id)  # type: ignore[attr-defined]
        if count
    ]


__all__ = ["USES_EXTENSION_POINT", "USES_POINT", "Holder", "Use", "of"]
