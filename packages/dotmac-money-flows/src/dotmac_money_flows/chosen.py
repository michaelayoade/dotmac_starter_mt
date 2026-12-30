"""One payment for several chosen invoices: what its target says.

The target names the account and, by what it holds, the choice, so choosing the
same invoices again is the same payment. Payments keeps which invoices it holds,
and refuses to ask for one of them again under another target."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import NAMESPACE_URL, UUID, uuid5

INVOICE_TARGET: Final = "invoice:"
#: Payments keeps the invoices of a target that starts with this.
CHOSEN_TARGET: Final = "chosen:"
CHECKING: Final = "checking"
UNDER_WAY: Final = "under_way"
_NAMESPACE: Final = uuid5(NAMESPACE_URL, "urn:dotmac:money-flows:chosen:v1")


def chosen_target(account_id: UUID, invoice_ids: Sequence[UUID]) -> str:
    held = ",".join(sorted(str(each) for each in set(invoice_ids)))
    return f"{CHOSEN_TARGET}{account_id}:{uuid5(_NAMESPACE, held)}"


def is_chosen(target: str | None) -> bool:
    return (target or "").startswith(CHOSEN_TARGET)


def account_of_chosen(target: str) -> UUID | None:
    try:
        return UUID(target.removeprefix(CHOSEN_TARGET).partition(":")[0])
    except ValueError:
        return None


def invoice_of(target: str) -> UUID | None:
    """The invoice a target names alone."""
    if not target.startswith(INVOICE_TARGET):
        return None
    try:
        return UUID(target.removeprefix(INVOICE_TARGET))
    except ValueError:
        return None
