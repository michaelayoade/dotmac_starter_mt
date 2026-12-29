"""The connections customers asks for. Plain declarations; the application says
whose they are. A published schema is never edited: a change is a new ``.vN``."""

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
    "map.geocode.v1": (
        "customers",
        "The point on the map of a written address",
        _object(["words"], words=_TEXT),
        _object(["host"], host=_TEXT),
    ),
}

__all__ = ["CONTRACTS"]
