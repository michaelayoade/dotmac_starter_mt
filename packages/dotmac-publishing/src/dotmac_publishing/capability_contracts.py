"""The connection publishing asks for: what is sent. A published schema is
never edited: a change is a new ``.vN`` id."""

from __future__ import annotations

from typing import Any, Final

_TEXT: dict[str, Any] = {"type": "string", "minLength": 1}

CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "social.post.publish.v1": (
        "publishing",
        "Publish one post",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["publication_attempt_id", "title", "body", "creative_refs"],
            "properties": {
                "publication_attempt_id": _TEXT,
                "title": _TEXT,
                "body": _TEXT,
                "creative_refs": {"type": "array", "items": _TEXT},
            },
        },
        None,
    ),
}

__all__ = ["CONTRACTS"]
