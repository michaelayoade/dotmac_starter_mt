"""`dotmac.deployment-order/v1`: verified first, then read, field by field.

Unknown fields are refused, and so is a field the operation does not carry.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from . import keys
from .refusal import Refusal

SCHEMA = "dotmac.deployment-order/v1"
UPDATE_AGENT = "update_agent"
IMAGE = re.compile(r"\A[a-z0-9][a-z0-9._:/-]{0,400}@sha256:[0-9a-f]{64}\Z")
ENVIRONMENT = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")
_ID = re.compile(r"\A[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
_PREPARE_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_VALUE_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_FIELDS = frozenset(
    {
        "schema",
        "server_id",
        "order_number",
        "deployment_id",
        "environment",
        "operation",
        "image",
        "source_commit",
        "expected_running_image",
        "desired_revision",
        "values",
        "prepare_id",
        "closes_app",
        "confirm_seconds",
        "backup_ref",
        "issued_at",
        "not_after",
    }
)
_PUTS_VALUES = ("prepare", "deploy", "try_again")
#: Which optional fields each operation carries, and no others.
_CARRIES: dict[str, frozenset[str]] = {
    "report": frozenset(),
    "prepare": frozenset({"image", "source_commit"}),
    "deploy": frozenset(
        {"image", "source_commit", "prepare_id", "closes_app", "confirm_seconds"}
    ),
    "try_again": frozenset(
        {"image", "source_commit", "prepare_id", "closes_app", "confirm_seconds"}
    ),
    "go_back": frozenset(),
    "restore": frozenset({"backup_ref"}),
    "back_up": frozenset(),
    "rehearse_backup": frozenset(),
    "confirm": frozenset(),
    UPDATE_AGENT: frozenset({"image", "source_commit"}),
}
OPERATIONS = tuple(_CARRIES)
_OPTIONAL = (
    "image",
    "source_commit",
    "prepare_id",
    "closes_app",
    "confirm_seconds",
    "backup_ref",
)
#: The longest a person may be given to confirm.
_MOST_CONFIRM_SECONDS = 86400


@dataclass(frozen=True)
class Order:
    server_id: str
    order_number: int
    deployment_id: str
    environment: str
    operation: str
    image: str | None
    source_commit: str | None
    expected_running_image: str | None
    values: dict[str, str]
    prepare_id: str | None
    closes_app: bool | None
    #: 0: nobody has to confirm.
    confirm_seconds: int | None
    backup_ref: str | None
    issued_at: str
    not_after: str

    def as_json(self) -> dict[str, Any]:
        """What the journal keeps. Values travel to the engine and no further."""
        kept = asdict(self)
        del kept["values"]
        return kept


def parse_time(text: object) -> datetime:
    if not isinstance(text, str):
        raise Refusal("order_malformed")
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise Refusal("order_malformed") from None
    if value.tzinfo is None:
        raise Refusal("order_malformed")
    return value


def _matching(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise Refusal("order_malformed")
    return value


def _optional(value: object, pattern: re.Pattern[str]) -> str | None:
    return None if value is None else _matching(value, pattern)


def _payload(envelope: object) -> bytes | None:
    try:
        if not isinstance(envelope, Mapping):
            raise TypeError
        return base64.b64decode(envelope["payload"], validate=True)
    except (KeyError, TypeError, ValueError):
        return None


def claimed_number(envelope: object) -> int | None:
    """The number an order says it has, so that a refusal can be answered.
    Nothing else of an unverified order is used."""
    try:
        number = json.loads(_payload(envelope) or b"")["order_number"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return number if type(number) is int and 0 < number < 2**63 else None


def verified(
    envelope: object, order_keys: tuple[bytes, ...]
) -> tuple[dict[str, Any], str]:
    """The signed document and the key that signed it. Nothing is parsed before
    the signature holds."""
    payload = _payload(envelope)
    try:
        signature = base64.b64decode(
            envelope["signature"],  # type: ignore[index]
            validate=True,
        )
    except (KeyError, TypeError, ValueError):
        signature = None
    if payload is None or signature is None:
        raise Refusal("order_unsigned")
    key = keys.verified(order_keys, payload, signature)
    if key is None:
        raise Refusal("order_signature")
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        raise Refusal("order_malformed") from None
    if not isinstance(data, dict):
        raise Refusal("order_malformed")
    return data, keys.fingerprint(key)


def digest(data: Mapping[str, Any]) -> str:
    """Tells the same order delivered again from another with its number."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _values(value: object, operation: str) -> dict[str, str]:
    if not isinstance(value, dict) or (value and operation not in _PUTS_VALUES):
        raise Refusal("order_malformed")
    for name, text in value.items():
        _matching(name, _VALUE_NAME)
        if not isinstance(text, str) or any(
            unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in text
        ):
            raise Refusal("order_malformed")
    return dict(value)


def read(data: Mapping[str, Any]) -> Order:
    """Anything that goes wrong while reading is a malformed order."""
    try:
        return _read(data)
    except Refusal:
        raise
    except Exception:
        raise Refusal("order_malformed") from None


def _read(data: Mapping[str, Any]) -> Order:
    if set(data) != _FIELDS or data["schema"] != SCHEMA:
        raise Refusal("order_malformed")
    number, operation = data["order_number"], data["operation"]
    if type(number) is not int or number < 1 or operation not in _CARRIES:
        raise Refusal("order_malformed")
    carries = _CARRIES[operation]
    if any((data[name] is not None) != (name in carries) for name in _OPTIONAL):
        raise Refusal("order_malformed")
    if data["closes_app"] is not None and type(data["closes_app"]) is not bool:
        raise Refusal("order_malformed")
    wait = data["confirm_seconds"]
    if wait is not None and (
        type(wait) is not int or not 0 <= wait <= _MOST_CONFIRM_SECONDS
    ):
        raise Refusal("order_malformed")
    if type(data["desired_revision"]) is not int:
        raise Refusal("order_malformed")
    if operation == UPDATE_AGENT:
        if (
            data["environment"] != ""
            or data["deployment_id"] != ""
            or data["expected_running_image"] is not None
        ):
            raise Refusal("order_malformed")
    else:
        _matching(data["environment"], ENVIRONMENT)
        _matching(data["deployment_id"], _ID)
    parse_time(data["issued_at"])
    parse_time(data["not_after"])
    return Order(
        server_id=_matching(data["server_id"], _ID),
        order_number=number,
        deployment_id=data["deployment_id"],
        environment=data["environment"],
        operation=operation,
        image=_optional(data["image"], IMAGE),
        source_commit=_optional(data["source_commit"], _COMMIT),
        expected_running_image=_optional(data["expected_running_image"], IMAGE),
        values=_values(data["values"], operation),
        prepare_id=_optional(data["prepare_id"], _PREPARE_ID),
        closes_app=data["closes_app"],
        confirm_seconds=data["confirm_seconds"],
        backup_ref=_optional(data["backup_ref"], _REF),
        issued_at=data["issued_at"],
        not_after=data["not_after"],
    )
