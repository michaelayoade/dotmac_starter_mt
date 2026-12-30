"""The point for what a supplier still has of ours, apart so the manifest can
name it."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

CONTRACT_DUES: Final = "procurement.contract_dues"


@dataclass(frozen=True, slots=True)
class ContractDues:
    code: str
    #: ``(db, tenant_id, supplier_party)`` -> one line for each thing still out.
    owing: Callable[[Session, UUID, UUID], Sequence[str]]
    #: Where the lines say more than a reader of contracts may know: the right
    #: that shows them, and what everybody else reads instead.
    permission: str = ""
    without: str = ""
