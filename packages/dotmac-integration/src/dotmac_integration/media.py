"""The media of a received message, fetched by the connector that received it.

``messaging.media.fetch.v1`` is a read served in request mode. The bytes come
back to the caller and are kept in no record and no log here; the caller takes
the type from the bytes themselves and stores them where outsiders' files go.
This module holds no HTTP client: which hosts may be asked is the connector's
own declaration.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa

from dotmac_integration.capability_registry import capability_registry
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.planes import bindings
from dotmac_integration.query_contract import (
    QueryInvocationError,
    QueryPreparationError,
    execute_prepared_query,
    prepare_query,
)
from dotmac_integration.spi import QueryResult, QueryStatus

MEDIA_FETCH: Final = "messaging.media.fetch.v1"
#: No caller may ask for more, whatever its own limit says.
MAX_MEDIA_BYTES: Final = 20 * 1024 * 1024
#: The final refusals a connector may answer with.
REFUSALS: Final = ("too_large", "gone", "not_allowed")
#: What of a message's attachment is handed to the connector.
#: Never an address: a connector asks its provider for that itself.
_REFERENCE: Final = (
    "provider_account_scope",
    "provider_media_id",
    "provider_message_id",
    "attachment_position",
)

_ID: Final[dict[str, Any]] = {"type": "string", "minLength": 1, "maxLength": 200}
COMMAND_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["provider_account_scope", "max_bytes"],
    "properties": {
        "provider_account_scope": _ID,
        "provider_media_id": _ID,
        "provider_message_id": _ID,
        "attachment_position": {"type": "integer", "minimum": 0, "maximum": 50},
        "max_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_MEDIA_BYTES},
    },
}
OBSERVATION_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "content_base64": {"type": "string"},
        "media_type": {"type": "string", "maxLength": 200},
        "refused": {"type": "string", "enum": list(REFUSALS)},
    },
}


class MediaRefused(RuntimeError):
    """No bytes. ``code`` is one of :data:`REFUSALS`, all final, or
    ``unavailable``: try again later."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def ask(
    sessions: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    capability_id: str,
    payload: Mapping[str, object],
) -> QueryResult | None:
    """One read asked of one connection, with no transaction open; ``None``
    where this connection can't be asked now."""
    try:
        registry = connector_registry()
        held = bindings(tenant_id)
        with sessions.transaction() as db:
            binding_id = db.scalar(
                sa.select(held.id).where(
                    held.installation_id == installation_id,
                    held.capability_id == capability_id,
                )
            )
            if binding_id is None:
                return None
            from dotmac_integration.tasks import _policy

            prepared = prepare_query(
                db,
                binding_id,
                dict(payload),
                registry=registry,
                capability_registry=capability_registry(),
                runtime_policy=_policy(sessions, tenant_id),
                tenant_id=tenant_id,
            )
        with running_in_task():
            return execute_prepared_query(
                prepared,
                registry=registry,
                capability_registry=capability_registry(),
            )
    except (QueryPreparationError, QueryInvocationError, LookupError):
        return None


def fetch_media(
    sessions: Any,
    *,
    tenant_id: UUID,
    installation_id: UUID,
    reference: Mapping[str, object],
    max_bytes: int,
) -> bytes:
    """The bytes of one attachment, asked of the connection that received it.
    For a task, with no transaction open."""
    limit = min(max_bytes, MAX_MEDIA_BYTES)
    if limit < 1:
        raise MediaRefused("too_large")
    payload: dict[str, object] = {"max_bytes": limit}
    for name in _REFERENCE:
        if (value := reference.get(name)) not in (None, ""):
            payload[name] = value
    result = ask(
        sessions,
        tenant_id=tenant_id,
        installation_id=installation_id,
        capability_id=MEDIA_FETCH,
        payload=payload,
    )
    if result is None:
        raise MediaRefused("unavailable")
    if result.status is QueryStatus.NOT_FOUND:
        raise MediaRefused("gone")
    if result.status is QueryStatus.INVALID_QUERY:
        raise MediaRefused("not_allowed")
    if result.status is not QueryStatus.SUCCEEDED:
        raise MediaRefused("unavailable")
    seen = result.observation or {}
    if refused := seen.get("refused"):
        raise MediaRefused(str(refused))
    try:
        content = base64.b64decode(str(seen["content_base64"]), validate=True)
    except (KeyError, binascii.Error, ValueError):
        raise MediaRefused("unavailable") from None
    if len(content) > limit:
        raise MediaRefused("too_large")
    return content


__all__ = [
    "COMMAND_SCHEMA",
    "MAX_MEDIA_BYTES",
    "MEDIA_FETCH",
    "OBSERVATION_SCHEMA",
    "REFUSALS",
    "MediaRefused",
    "fetch_media",
]
