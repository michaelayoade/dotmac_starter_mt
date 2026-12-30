"""The connections payments asks for: what is sent and what comes back.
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
_PAYMENT_COMMAND = _object(
    ["intent_reference", "amount", "currency", "currency_minor_units"],
    intent_reference=_TEXT,
    amount={"type": "string", "pattern": "^[0-9]+(\\.[0-9]+)?$"},
    currency={"type": "string", "pattern": "^[A-Z]{3}$"},
    currency_minor_units={"type": "integer", "minimum": 0, "maximum": 4},
    return_url=_TEXT,
    payer_contact=_TEXT,
    mandate_ref=_TEXT,
    merchant_reference=_TEXT,
)
#: A provider that gives no page to pay on returns nothing.
_PAYMENT_RESULT: dict[str, Any] = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "properties": {"checkout_url": {"type": "string", "pattern": "^https://"}},
}
_REFERENCE_REQUEST = _object(["number"], number=_TEXT)
_REFERENCE_ANSWER = _object(
    ["state", "reference", "live"],
    #: The connector's reading of its provider; "" is not known.
    state={"type": "string", "enum": ["under_way", "paid", "failed", ""]},
    #: The provider's own word, kept as evidence and read by nobody else.
    provider_status=_TEXT,
    #: What was really paid.
    amount=_TEXT,
    currency=_TEXT,
    reference=_TEXT,
    provider_reference=_TEXT,
    live={"type": "boolean"},
    paid_at={"type": ["string", "null"]},
    paid_on={"type": ["string", "null"]},
)


CONTRACTS: Final[dict[str, tuple[str, str, dict[str, Any], dict[str, Any] | None]]] = {
    "payments.reference.status.v1": (
        "payments",
        "What a payment reference has come to",
        _REFERENCE_REQUEST,
        _REFERENCE_ANSWER,
    ),
    "payments.settlement.observation.v1": (
        "payments",
        "What a payment provider says of money it took, gave back or disputes",
        {"type": "object"},
        {
            "type": "object",
            "required": ["observation_kind", "amount"],
            "properties": {
                "observation_kind": _TEXT,
                "amount": _object(["amount", "currency"], amount=_TEXT, currency=_TEXT),
                "merchant_reference": _TEXT,
                "provider_status": _TEXT,
            },
        },
    ),
    "payments.reference.issuance.v1": (
        "payments",
        "Get a reference to pay by",
        _object(
            [
                "order_id",
                "amount",
                "currency",
                "currency_minor_units",
                "service_type_id",
                "payer_name",
                "payer_email",
            ],
            order_id=_TEXT,
            amount={"type": "string", "pattern": "^[0-9]+(\\.[0-9]+)?$"},
            currency={"type": "string", "pattern": "^[A-Z]{3}$"},
            currency_minor_units={"type": "integer", "minimum": 0, "maximum": 4},
            service_type_id=_TEXT,
            payer_name=_TEXT,
            payer_email=_TEXT,
            payer_phone=_TEXT,
            description=_TEXT,
        ),
        None,
    ),
    "payments.intent.v1": (
        "payments",
        "Ask a payer for one payment",
        _PAYMENT_COMMAND,
        None,
    ),
}

#: capability -> what a connector may return after doing it
RESULTS: Final[dict[str, dict[str, Any]]] = {"payments.intent.v1": _PAYMENT_RESULT}

__all__ = ["CONTRACTS", "RESULTS"]
