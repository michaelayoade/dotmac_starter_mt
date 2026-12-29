"""More ways to find a customer, each given by the module that keeps the key:
a service's login, an address, a device's serial number. Customers names none
of them.

A key is asked only of who holds its owner's right. Without it the words are
not looked for at all, so the answer is the same whether or not the key exists.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

SEARCH_KEYS_POINT: Final = "customers.search_keys"
#: At most this many customers are added by one key.
MOST: Final = 200


@dataclass(frozen=True, slots=True)
class SearchKey:
    """One kind of key. ``find(db, tenant_id, words, limit)`` answers
    ``(customer account id, what matched)``; ``right`` is the owner's right to
    read what it matches."""

    code: str
    right: str
    find: Callable[[Session, UUID, str, int], Sequence[tuple[UUID, str]]]


def keys() -> tuple[SearchKey, ...]:
    try:
        entries: Any = active_contributions(SEARCH_KEYS_POINT)
    except ContributionError:
        return ()
    return tuple(entry.target for entry in entries)


def rights() -> frozenset[str]:
    return frozenset(key.right for key in keys())


def found(
    db: Session, tenant_id: UUID, words: str, holds: Callable[[str], bool]
) -> dict[UUID, str]:
    """Customer account id to what matched, by the keys this person may read."""
    term = words.strip()
    out: dict[UUID, str] = {}
    if len(term) < 2:
        return out
    for key in keys():
        if not holds(key.right):
            continue
        for account_id, said in key.find(db, tenant_id, term, MOST):
            out.setdefault(account_id, said)
    return out


__all__ = ["MOST", "SEARCH_KEYS_POINT", "SearchKey", "found", "keys", "rights"]
