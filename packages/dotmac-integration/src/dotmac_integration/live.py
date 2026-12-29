"""Calls that cannot wait for the queue: sign-in and file storage.

A person is waiting, so the web process calls the connector itself, with the
connector's own short time limit. The connection, its address, on/off, test and
status are on the connections page like any other. Which connection serves a
capability is chosen there ("Provides").

The web process cannot open a sealed password, so the values a connector names
in ``live_secrets`` are also kept as secret settings it can read (as the verify
token of a callback is). Nothing else of the connection is readable there.

A connector that serves one declares:

``live_capabilities``                the capabilities
``live_secrets``                     which passwords its client needs
``live_client(capability_id, *, config, secrets)``   the client

What a client offers is its capability's:

``identity.sign_in.v1``   ``issuer``, ``client_id``, ``client_secret``,
                          ``get_json(url, *, timeout)``,
                          ``post_form(url, *, data, auth, timeout)`` (the
                          transport ``dotmac-auth-oidc`` takes)
``storage.object.v1``     ``put(key, content, *, content_type, size_bytes,
                          checksum_sha256)``, ``open(key)``, ``exists(key)``,
                          ``delete(key)``, ``list(prefix)`` giving
                          ``(key, size, modified)``; ``FileNotFoundError``,
                          ``FileExistsError`` and ``ConnectionError``
``monitoring.errors.v1``  ``address``, ``key`` (see ``error_address``)

``map.tiles.v1``          ``credit``, ``host``, ``browser_url``
``app.work.find.v1``      ``ask(words)`` giving the checked response

A client holds the password: never keep, log or show it.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable
from uuid import UUID

from dotmac_integration import checks, handshake
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.spi import NETWORK_TARGETS_CONFIG_KEY

SIGN_IN: Final = "identity.sign_in.v1"
STORAGE: Final = "storage.object.v1"


class NotConnected(LookupError):
    """No connection for this is chosen and switched on."""


@runtime_checkable
class LiveConnector(Protocol):
    """A connector that serves calls which cannot wait."""

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> object: ...


@dataclass(frozen=True, slots=True)
class Live:
    connection_id: UUID
    client: Any = field(repr=False)


def sign_in_connections(db: Any, tenant_id: UUID) -> list[tuple[str, str, str]]:
    """``(connection id, name, issuer)`` of every sign-in connection that is on,
    whichever one "Provides" names."""
    from dotmac_integration import connections

    found = []
    for connection in connections.listed(db, tenant_id):
        if checks._serving(db, tenant_id, SIGN_IN, str(connection.id)) is None:
            continue
        revision = connections.current_revision(db, connection)
        config = {} if revision is None else dict(revision.config_json or {})
        issuer = str(config.get("issuer") or "")
        found.append((str(connection.id), str(connection.name), issuer))
    return found


def live_client(
    db: Any, tenant_id: UUID, capability_id: str, connection_id: str = ""
) -> Live:
    """The client of ``connection_id``, or of the connection chosen for
    ``capability_id``. The caller decides who may use it."""
    serving = checks._serving(db, tenant_id, capability_id, connection_id)
    return _client(db, tenant_id, capability_id, serving)


def live_client_of(
    db: Any, tenant_id: UUID, capability_id: str, connection_id: UUID
) -> Live:
    """The client of one named connection, while it is on: for what was begun
    or kept there, whatever is chosen now."""
    serving = checks._serving(db, tenant_id, capability_id, str(connection_id))
    return _client(db, tenant_id, capability_id, serving)


def _client(db: Any, tenant_id: UUID, capability_id: str, serving: Any) -> Live:
    from dotmac_integration import connections

    if serving is None:
        raise NotConnected(capability_id)
    connection = serving[0]
    plugin = connector_registry().plugin(connection.connector_key)
    revision = connections.current_revision(db, connection)
    config = {} if revision is None else dict(revision.config_json or {})
    # engine-owned: a configuration never supplies its own targets
    config.pop(NETWORK_TARGETS_CONFIG_KEY, None)
    if (
        plugin.manifest.fleet_port_ranges
        and revision is not None
        and revision.network_targets_json
    ):
        config[NETWORK_TARGETS_CONFIG_KEY] = deepcopy(revision.network_targets_json)
    secrets = {
        name: handshake.read(db, tenant_id, connection.id, name)
        for name in getattr(plugin, "live_secrets", ())
    }
    if (
        capability_id not in getattr(plugin, "live_capabilities", ())
        or not all(secrets.values())
        or not isinstance(plugin, LiveConnector)
    ):
        raise NotConnected(capability_id)
    client = plugin.live_client(capability_id, config=config, secrets=secrets)
    return Live(connection.id, client)


__all__ = [
    "SIGN_IN",
    "STORAGE",
    "Live",
    "NotConnected",
    "live_client",
    "live_client_of",
    "sign_in_connections",
]
