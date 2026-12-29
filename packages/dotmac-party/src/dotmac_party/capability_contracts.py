"""The connections party asks for: what is sent and what comes back.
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
_IDENTITY_REQUEST = _object(
    ["number"],
    number=_TEXT,
    first_name=_TEXT,
    last_name=_TEXT,
    date_of_birth=_TEXT,
)
_IDENTITY_ANSWER = _object(
    ["matches"],
    matches={
        **_object(
            [],
            first_name={"type": "boolean"},
            last_name={"type": "boolean"},
            date_of_birth={"type": "boolean"},
        ),
        "minProperties": 1,
    },
)


CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "identity.sign_in.v1": (
        "party",
        "Sign in through an outside provider",
        _object([]),
        _object(["issuer"], issuer=_TEXT),
    ),
    "identity.check.v1": (
        "party",
        "Whether an identity number fits a person",
        _IDENTITY_REQUEST,
        _IDENTITY_ANSWER,
    ),
}

__all__ = ["CONTRACTS"]
