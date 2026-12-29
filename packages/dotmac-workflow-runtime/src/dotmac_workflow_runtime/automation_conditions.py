"""A rule's conditions, and the page's rows for them.

What a condition means is the kernel's (``dotmac_kernel.conditions``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dotmac_kernel.conditions import OPERATORS, leaves, met, text_of


def tree_of(match: str, rows: Sequence[Mapping[str, str]]) -> list[dict[str, Any]]:
    """The page's rows as a tree. Rows of one group number are combined the other
    way round from the top: with "all" on top, a group is "any of them"."""
    top: list[dict[str, Any]] = []
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        leaf: dict[str, Any] = {k: row[k] for k in ("field", "op", "value")}
        if row.get("was"):
            leaf["was"] = "1"
        item = {"not": leaf} if row.get("negate") else leaf
        group = row.get("group", "")
        (groups.setdefault(group, []) if group else top).append(item)
    inner = "any" if match != "any" else "all"
    top.extend({inner: items} for _, items in sorted(groups.items()))
    return [{"any": top}] if match == "any" and top else top


def rows_of_tree(
    conditions: Sequence[Mapping[str, Any]],
) -> tuple[str, list[dict[str, str]]]:
    """The page's ``match`` and rows for a stored tree."""
    items = list(conditions)
    match = "all"
    if len(items) == 1 and "any" in items[0]:
        match, items = "any", list(items[0]["any"])
    rows: list[dict[str, str]] = []

    def row(item: Mapping[str, Any], group: str) -> None:
        negate = "not" in item
        leaf = item["not"] if negate else item
        rows.append(
            {
                "field": leaf.get("field", ""),
                "op": leaf.get("op", "is"),
                "value": leaf.get("value", ""),
                "was": "1" if leaf.get("was") else "",
                "negate": "1" if negate else "",
                "group": group,
            }
        )

    number = 0
    for item in items:
        inner = item.get("any" if match == "all" else "all")
        if inner is None:
            row(item, "")
        else:
            number += 1
            for one in inner:
                row(one, str(number))
    return match, rows


__all__ = ["OPERATORS", "leaves", "met", "rows_of_tree", "text_of", "tree_of"]
