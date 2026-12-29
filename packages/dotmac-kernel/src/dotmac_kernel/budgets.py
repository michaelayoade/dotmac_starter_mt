"""Asking whether money may still be spent, without knowing who keeps budgets.

The module that keeps budgets binds its check when the application is composed;
whoever takes a purchase request asks it. Nothing bound: nothing is said.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.exceptions import ConflictError


@dataclass(frozen=True, slots=True)
class Asked:
    day: date
    amount: Decimal
    #: A ledger account, where the request knows it.
    account_id: UUID | None = None
    #: (record kind, id): the department the money is asked for.
    records: tuple[tuple[str, UUID], ...] = ()


#: Returns "" or what to warn; raises `OverBudget` where it refuses.
Check = Callable[[Session, UUID, Sequence[Asked]], str]


class OverBudget(ConflictError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="over_budget")


#: What would be left once this is spent, at the tightest budget drawn on;
#: ``None`` where no budget covers it.
Left = Callable[[Session, UUID, Sequence[Asked]], Decimal | None]

_check: Check | None = None
_left: tuple[Left, str] | None = None


def bind_budgets(check: Check, left: Left | None = None, *, read: str = "") -> None:
    """``read``: the right to see a budget's figures, without which ``left``
    tells nobody anything."""
    global _check, _left
    if (left is None) != (not read):
        raise ValueError("say what is left together with the right to read it")
    _check = check
    _left = None if left is None else (left, read)


def check_budget(db: Session, tenant_id: UUID, asked: Sequence[Asked]) -> str:
    return "" if _check is None else _check(db, tenant_id, asked)


def budget_left(
    db: Session,
    tenant_id: UUID,
    asked: Sequence[Asked],
    holds: Callable[[str], bool],
) -> Decimal | None:
    """What is left, for somebody who may read budgets; else nothing."""
    if _left is None or not holds(_left[1]):
        return None
    return _left[0](db, tenant_id, asked)


__all__ = ["Asked", "OverBudget", "bind_budgets", "budget_left", "check_budget"]
