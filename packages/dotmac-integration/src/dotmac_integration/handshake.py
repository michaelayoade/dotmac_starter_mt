"""The question some providers ask before they call an address.

It must be answered while they wait, so the web process answers it, and it
cannot open a sealed password. The one value needed for it, the verify token a
connector names in ``handshake_secrets``, is therefore also kept as a secret
setting the web process can read. It opens nothing else: no signing key, no
access token.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_scopes import ScopeKindSpec, SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingDomain,
    SettingSpec,
    SettingValueType,
    StrictSettingResolutionError,
    register_specs,
    resolve_strict,
    write_owned,
)

from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.ingress import (
    Acknowledgement,
    EndpointAddress,
    IngressOperation,
    IngressRefused,
    challenge_response,
    prepare_ingress,
)
from dotmac_integration.spi import IngressRequest

SCOPE_KIND: Final = "integration_connection"
SCOPE: Final = ScopeKindSpec(
    SCOPE_KIND, rank=200, description="One value of one connection."
)
_COMMAND: Final = "integration.connections"
TOKEN: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="callback.handshake_token",
    value_type=SettingValueType("string"),
    default="",
    label="A password the web process reads",
    description="Typed on the connection's page.",
    is_secret=True,
    owned_by=_COMMAND,
    change_in="the connection's page",
)
register_specs([TOKEN])
#: The longest echo sent back. Providers send a short number or random text.
MAX_ECHO: Final = 256


def secret_names(plugin: Any) -> tuple[str, ...]:
    return tuple(getattr(plugin, "handshake_secrets", ()))


def web_readable(plugin: Any) -> tuple[str, ...]:
    """Every password of a connector that the web process must be able to read:
    for a provider's question, and for calls made while a person waits."""
    return (*secret_names(plugin), *getattr(plugin, "live_secrets", ()))


def read(db: Any, tenant_id: UUID, connection_id: UUID, name: str) -> str:
    """The kept value, or "" if there is none."""
    try:
        value = resolve_strict(db, TOKEN, scope=_scope(tenant_id, connection_id, name))
    except StrictSettingResolutionError:
        return ""
    return str(value or "")


def _scope(tenant_id: UUID, connection_id: UUID, name: str) -> SettingScope:
    return SettingScope(
        kind=SCOPE_KIND,
        tenant_id=tenant_id,
        scope_id=uuid.uuid5(connection_id, name),
    )


def keep(
    db: Any,
    *,
    tenant_id: UUID,
    connection_id: UUID,
    name: str,
    value: str,
    actor_party_id: UUID,
) -> None:
    write_owned(
        db,
        TOKEN,
        value,
        command=_COMMAND,
        scope=_scope(tenant_id, connection_id, name),
        changed_by=SettingChangeContext(actor_party_id=actor_party_id),
        reason="entered on the connection page",
    )


class _Readable:
    """Stands where the sealed values stand, holding the verify token only."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def open(self, secret_refs: Mapping[str, object]) -> dict[str, str]:
        return dict(self._values)


def answer(
    db: Any,
    *,
    key: str,
    request: IngressRequest,
    registry: ConnectorRegistry,
    tenant_id: UUID,
) -> bytes | None:
    """The bytes to echo, or ``None``. Writes nothing.

    Only an echo of something the request itself carries is ever returned, so
    no connector can make this address say anything else.
    """
    try:
        prepared = prepare_ingress(
            db,
            endpoint=EndpointAddress(key),
            registry=registry,
            operation=IngressOperation.HANDSHAKE,
            tenant_id=tenant_id,
        )
        values: dict[str, str] = {}
        for name in secret_names(registry.plugin(prepared.connector_key)):
            try:
                value = resolve_strict(
                    db,
                    TOKEN,
                    scope=_scope(tenant_id, prepared.installation_id, name),
                )
            except StrictSettingResolutionError:
                continue
            if value:
                values[name] = value
        if not values:
            return None
        answered: Acknowledgement = challenge_response(
            dataclasses.replace(
                prepared,
                sealed=_Readable(values),  # type: ignore[arg-type]
                secret_refs={name: name for name in values},
            ),
            request=request,
            registry=registry,
        )
    except IngressRefused:
        return None
    finally:
        values = {}
    body = answered.body
    echoed = {value.encode() for value in request.params.values()}
    if body not in echoed or len(body) > MAX_ECHO or body in (b"",):
        return None
    return body


__all__ = [
    "MAX_ECHO",
    "SCOPE",
    "TOKEN",
    "answer",
    "keep",
    "read",
    "secret_names",
    "web_readable",
]
