"""The connections ai operations asks for: what is sent and what comes back.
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


CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "ai.model.v1": (
        "ai_operations",
        "Ask a model for one turn",
        _object(
            ["messages", "tools"],
            messages={"type": "array", "items": {"type": "object"}},
            tools={"type": "array", "items": {"type": "object"}},
            used_tokens_this_month={"type": "integer", "minimum": 0},
            check={"type": "boolean"},
        ),
        _object(
            [],
            text={"type": "string"},
            calls={"type": "array", "items": {"type": "object"}},
            input_tokens={"type": "integer", "minimum": 0},
            output_tokens={"type": "integer", "minimum": 0},
            model={"type": "string"},
            problem={"type": "string"},
        ),
    ),
}

__all__ = ["CONTRACTS"]
