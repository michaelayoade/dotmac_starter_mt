"""What a daily total and a control figure of a sending application are called, where
they are shown as refused: name and number, and nothing else of what they hold."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_accounting import total_vat

TOTALS: Final = total_vat._TOTALS
FIGURES: Final = total_vat._FIGURES


def _word(value: object, longest: int) -> str:
    """A name as it is said, or "": what can't be read may hold anything there."""
    said = value if isinstance(value, str) else ""
    return said if said.isidentifier() and len(said) <= longest else ""


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return ""
    said = str(value)
    return said if said.isascii() and said.isdigit() and len(said) <= 12 else ""


def _record(payload: Mapping[str, object]) -> Mapping[str, object]:
    said = payload.get("record")
    return said if isinstance(said, Mapping) else {}


def total_named(owner: object, currency: object, number: object) -> str:
    return f"total {owner} {currency} #{number}"


def total_called(payload: Mapping[str, object]) -> str:
    """The name of a delivered total, as the control figure's row says it."""
    said = _record(payload)
    parts = (
        _word(said.get("owner"), 40),
        _word(said.get("currency"), 3),
        _number(said.get("number")),
    )
    return total_named(*parts) if all(parts) else ""


def figure_called(payload: Mapping[str, object]) -> str:
    number = _number(_record(payload).get("number"))
    return f"control figure #{number}" if number else ""


__all__ = [
    "FIGURES",
    "TOTALS",
    "figure_called",
    "total_called",
    "total_named",
]
