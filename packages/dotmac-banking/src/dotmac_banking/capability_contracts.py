"""The connections banking asks for: what is sent and what comes back.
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
_ACCOUNT_REQUEST = _object(["number", "bank_code"], number=_TEXT, bank_code=_TEXT)
_ACCOUNT_ANSWER = _object(["holder_name"], holder_name=_TEXT)
_BANKS_REQUEST = _object([])
_BANKS_ANSWER = _object(
    ["banks"],
    banks={"type": "array", "items": _object(["code", "name"], code=_TEXT, name=_TEXT)},
)


CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "bank.account.check.v1": (
        "banking",
        "Who holds a bank account",
        _ACCOUNT_REQUEST,
        _ACCOUNT_ANSWER,
    ),
    "bank.list.v1": (
        "banking",
        "The banks and their codes",
        _BANKS_REQUEST,
        _BANKS_ANSWER,
    ),
}

__all__ = ["CONTRACTS"]
