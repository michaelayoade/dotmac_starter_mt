"""The connection a work mailbox is made through: what is sent. A published
schema is never edited: a change is a new ``.vN`` id."""

from __future__ import annotations

from typing import Any, Final

_TEXT: Final = {"type": "string", "maxLength": 254}

CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "mail.account.v1": (
        "people",
        "Make a mailbox, set its first password and suspend it",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["operation", "address", "mark"],
            "properties": {
                "operation": {"enum": ["make", "first_password", "suspend"]},
                "address": _TEXT,
                "mark": _TEXT,
                "name": _TEXT,
                # the name of a sealed value, never a value
                "password": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["secret"],
                    "properties": {"secret": _TEXT},
                },
            },
        },
        None,
    ),
}

__all__ = ["CONTRACTS"]
