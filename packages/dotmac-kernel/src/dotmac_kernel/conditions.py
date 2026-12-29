"""What a condition means: of an automation rule, and of a need.

A list means all of them. An item is one test, ``{"field", "op", "value"}`` with
``"was": "1"`` for the value before the change, or a group: ``{"all": [...]}``,
``{"any": [...]}``, ``{"not": item}``. A test of a field that can't be read is
neither met nor not met, so ``not`` never turns it into met.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

OPERATORS: Final = (
    "is",
    "is_not",
    "contains",
    "greater",
    "less",
    "empty",
    "not_empty",
)
_GROUPS: Final = ("all", "any")


def text_of(value: Any) -> str:
    value = getattr(value, "value", value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _order(left: Any, right: str) -> int | None:
    """-1, 0 or 1; ``None`` when the two can't be compared."""
    try:
        if isinstance(left, datetime):
            other: Any = date.fromisoformat(right)
            left = left.date()
        elif isinstance(left, date):
            other = date.fromisoformat(right)
        else:
            left, other = Decimal(text_of(left)), Decimal(right)
    except (ValueError, InvalidOperation):
        return None
    return int(left > other) - int(left < other)


def _test(row: Mapping[str, Any], one: Mapping[str, Any]) -> bool | None:
    name, op, wanted = one["field"], one["op"], one.get("value", "")
    if name not in row:
        return None
    held = row[name]
    text = text_of(held)
    if op == "is":
        return text.casefold() == wanted.casefold()
    if op == "is_not":
        return text.casefold() != wanted.casefold()
    if op == "contains":
        return wanted.casefold() in text.casefold()
    if op == "empty":
        return not text
    if op == "not_empty":
        return bool(text)
    if held is None:
        return False
    # a value kept from before a change is text
    if isinstance(held, str):
        try:
            held = date.fromisoformat(held[:10]) if "-" in held[1:] else held
        except ValueError:
            return False
    found = _order(held, wanted)
    return found == (1 if op == "greater" else -1)


def _value(
    row: Mapping[str, Any], before: Mapping[str, Any], item: Mapping[str, Any]
) -> bool | None:
    if "not" in item:
        held = _value(row, before, item["not"])
        return None if held is None else not held
    for word in _GROUPS:
        if word in item:
            found = [_value(row, before, inner) for inner in item[word]]
            decides = word == "any"
            if decides in found:
                return decides
            return None if None in found or not found else not decides
    return _test(before if item.get("was") else row, item)


def holds(row: Mapping[str, Any], item: Mapping[str, Any]) -> bool | None:
    """One item against a row: ``None`` where it can't be read."""
    return _value(row, {}, item)


def met(
    row: Mapping[str, Any],
    conditions: Sequence[Mapping[str, Any]],
    before: Mapping[str, Any] | None = None,
) -> bool:
    """All of the listed ones."""
    old = before or {}
    return all(_value(row, old, item) is True for item in conditions)


def leaves(conditions: Sequence[Mapping[str, Any]]) -> Iterator[Mapping[str, Any]]:
    """Every single test in the tree."""
    for item in conditions:
        if "not" in item:
            yield from leaves([item["not"]])
        elif "all" in item:
            yield from leaves(item["all"])
        elif "any" in item:
            yield from leaves(item["any"])
        else:
            yield item


__all__ = ["OPERATORS", "holds", "leaves", "met", "text_of"]
