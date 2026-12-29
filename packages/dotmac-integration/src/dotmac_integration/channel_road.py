"""Tells the kernel's channel list what the installed connectors declare and
which connections are set up."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels

logger = logging.getLogger(__name__)
#: Not set up yet, or gone.
_UNSET = ("draft", "validating", "retired")


def declared_channels() -> list[channels.Channel]:
    from dotmac_integration.connector_source import connector_registry

    registry = connector_registry()
    found: list[channels.Channel] = []
    for key in sorted(registry.keys):
        plugin = registry.plugin(key)
        found += map(channels.fitted, getattr(plugin, "channels", ()))
    return found


def connections(db: Any, tenant_id: UUID) -> list[channels.Connection]:
    from dotmac_integration.connector_source import connector_registry
    from dotmac_integration.planes import bindings, installations

    registry = connector_registry()
    held, bound = installations(tenant_id), bindings(tenant_id)
    query = sa.select(held).where(held.state.not_in(_UNSET)).order_by(held.name)
    if hasattr(held, "tenant_id"):
        query = query.where(held.tenant_id == tenant_id)
    found: list[channels.Connection] = []
    for installation in db.scalars(query):
        try:
            plugin = registry.plugin(installation.connector_key)
        except Exception as fault:  # not offered; a saved choice then waits
            logger.warning("connector unavailable: %s", type(fault).__name__)
            continue
        said = {c.code: c for c in getattr(plugin, "channels", ())}
        sends = getattr(plugin, "message_channels", {})
        brings = getattr(plugin, "lead_channels", {})
        enabled = installation.state == "enabled"
        held_on = set(
            db.scalars(
                sa.select(bound.capability_id).where(
                    bound.installation_id == installation.id,
                    bound.state == "enabled",
                )
            )
        )
        for code in {**sends, **brings}:
            on = enabled and code in sends and sends[code] in held_on
            item = (
                channels.fitted(said[code]) if code in said else channels.channel(code)
            )
            found.append(
                channels.Connection(
                    installation.id,
                    installation.name,
                    item,
                    on,
                    "" if enabled else "This connection is switched off",
                    messages=code in sends,
                    leads_on=enabled and code in brings and brings[code] in held_on,
                )
            )
    return found


def would_send(db: Any, tenant_id: UUID, code: str, category: str) -> bool:
    """The very choice the sending makes: the connection chosen for this kind of
    message, or for the rest, switched on with that capability."""
    from dotmac_integration.messages import _sender

    return _sender(db, tenant_id, code, category) is not None


def text_place(
    db: Any,
    tenant_id: UUID,
    code: str,
    category: str,
    connection_id: UUID | None,
) -> str:
    """Where the text goes on the connection that would send it now."""
    from dotmac_integration.messages import _sender, _template

    found = _sender(db, tenant_id, code, category, connection_id)
    if found is None:
        return ""
    template = _template(db, tenant_id, found[0].installation_id, category)
    if template is None:
        return "whole"
    return "line" if int(template.get("params") or 0) == 1 else ""


channels.install_channel_source(declared_channels)
channels.install_connections(connections)
channels.install_sender(would_send)
channels.install_text_place(text_place)
