"""The connections staff workspace asks for: what is sent and what comes back.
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
    "map.tiles.v1": (
        "staff_workspace",
        "Map background tiles",
        _object([]),
        _object(["host"], host=_TEXT),
    ),
}

__all__ = ["CONTRACTS"]
