"""Which channel a routing rule may name: those of the connections that are set
up, never a typed one."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel import channels
from sqlalchemy.orm import Session

#: What the inbox takes with no connection: its own web chat, and what staff
#: write by hand.
_OWN: Final = {"webchat": "Web chat", "manual": "By hand"}


def offered(db: Session, tenant_id: UUID) -> dict[str, str]:
    """``{code: name}``. An app with nothing that sets connections up offers its
    installed channels."""
    if channels.connections_known():
        found = {
            c.channel.code: c.channel.name
            for c in channels.offered(db, tenant_id, "reply")
        }
    else:
        found = {code: one.name for code, one in channels.declared().items()}
    return {**found, **_OWN}


__all__ = ["offered"]
