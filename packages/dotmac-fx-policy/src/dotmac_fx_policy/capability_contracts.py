"""The connections fx policy asks for: what is sent and what comes back.
Plain declarations; the application says whose they are. A published schema is
never edited: a change is a new ``.vN`` id."""

from __future__ import annotations

from typing import Any, Final


def _object(required: list[str], **properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


_TEXT: dict[str, Any] = {"type": "string", "minLength": 1}


CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "fx.rates.daily.v1": (
        "fx_policy",
        "Daily exchange rates",
        _object([]),
        _object(["date"], date=_TEXT, currencies={"type": "integer"}),
    ),
}

__all__ = ["CONTRACTS"]
