"""Which ledger account stock books on, asked in one place.

The item's own, else its group's (or a group that group belongs to), else the
company's. A group names stock, cost of goods and count and correction.
"Received, not yet billed" and "stock difference" are written by one document
and cleared by another, so they stay one per company.

An account is read when a booking is made: a change counts for new bookings
and posted entries stay as they are.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner, active_contributions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.models import (
    SCHEMA,
    Item,
    ItemCategory,
    StockPostingAccounts,
)

#: What a group may name; an item names the first two.
GROUPED: Final = (
    ("stock_account", "Stock"),
    ("cost_account", "Cost of goods"),
    ("adjustment_account", "Count and correction"),
)

#: Partners give ``names(db, tenant_id, ids) -> {id: words}``.
NAMES_POINT: Final = "inventory.account_names"


@dataclass(frozen=True)
class Applied:
    """The account that applies and who named it; ``account`` empty: nobody."""

    account: str | None
    source: str


def groups_of(
    db: Session, tenant_id: UUID, category_id: UUID | None
) -> list[ItemCategory]:
    """The group and those it belongs to, nearest first."""
    found: list[ItemCategory] = []
    seen: set[UUID] = set()
    # asked during a booking: nothing half done is written by asking
    with db.no_autoflush:
        while category_id is not None and category_id not in seen:
            seen.add(category_id)
            group = db.scalar(
                select(ItemCategory).where(
                    ItemCategory.tenant_id == tenant_id,
                    ItemCategory.id == category_id,
                )
            )
            if group is None:
                break
            found.append(group)
            category_id = group.parent
    return found


def _applied(
    field: str,
    item: Item,
    groups: Iterable[ItemCategory],
    company: StockPostingAccounts | None,
) -> Applied:
    own = getattr(item, field, None)
    if own:
        return Applied(str(own), "this item")
    for group in groups:
        named = getattr(group, field)
        if named:
            return Applied(str(named), f"group {group.name}")
    said = None if company is None else getattr(company, field)
    return Applied(said or None, "the company" if said else "")


def applied(
    db: Session,
    item: Item,
    field: str,
    company: StockPostingAccounts | None,
) -> Applied:
    """The one lookup every booking and page uses."""
    groups = groups_of(db, item.tenant_id, item.category_id)
    return _applied(field, item, groups, company)


def company_accounts(db: Session, tenant_id: UUID) -> StockPostingAccounts | None:
    return db.scalar(
        select(StockPostingAccounts).where(StockPostingAccounts.tenant_id == tenant_id)
    )


#: ``grouped``: each group with the stock account it or its parents name. For
#: the stock money total, which needs the same order in SQL.
GROUPED_STOCK_SQL: Final = f"""
    WITH RECURSIVE grouped(id, account) AS (
        SELECT c.id, c.stock_account::text
        FROM {SCHEMA}.item_categories c
        WHERE c.tenant_id = :tenant_id AND c.parent IS NULL
        UNION ALL
        SELECT c.id, coalesce(c.stock_account::text, g.account)
        FROM {SCHEMA}.item_categories c
        JOIN grouped g ON c.parent = g.id
        WHERE c.tenant_id = :tenant_id
    )
"""  # noqa: S608 - own schema and literals; values are bound


def _names(db: Session, tenant_id: UUID, ids: set[str]) -> dict[str, str]:
    for one in active_contributions(NAMES_POINT):
        assert isinstance(one, Partner)
        return one.target.names(db, tenant_id, sorted(ids))
    return {}


def applied_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    """On an item's page: each account that applies and where it comes from."""
    tenant_id = scope.tenant_id
    company = company_accounts(db, tenant_id)
    if company is not None and not company.books:
        return dict.fromkeys(ids, "Stock is not booked in the ledger")
    items = db.scalars(
        select(Item).where(Item.tenant_id == tenant_id, Item.id.in_(list(ids)))
    ).all()
    found = {}
    for item in items:
        groups = groups_of(db, tenant_id, item.category_id)
        found[item.id] = [
            (label, _applied(field, item, groups, company)) for field, label in GROUPED
        ]
    wanted = {a.account for rows in found.values() for _, a in rows if a.account}
    names = _names(db, tenant_id, wanted) if wanted else {}
    return {
        key: "; ".join(
            f"{label}: {names.get(a.account, a.account)} ({a.source})"
            if a.account
            else f"{label}: not set"
            for label, a in rows
        )
        for key, rows in found.items()
    }


__all__ = [
    "GROUPED",
    "GROUPED_STOCK_SQL",
    "NAMES_POINT",
    "Applied",
    "applied",
    "applied_column",
    "company_accounts",
    "groups_of",
]
