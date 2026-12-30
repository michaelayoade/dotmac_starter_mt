"""The devices a connection may reach.

One connection holds the login, certificate rules and limits for a group of
devices. Their addresses come from the network module's records, which the
application installs here as a lister: there is no second list in the
integrator. A call that names an address not listed for its connection, or
made while no lister is installed, is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final
from uuid import UUID

#: The payload and step-input key that names a device of a shared connection.
ADDRESS_KEY: Final = "device_address"
Lister = Callable[[Any, UUID, str], frozenset[str]]
_LISTER: list[Lister] = []


class NotListed(ValueError):
    pass


def install_device_list(lister: Lister) -> None:
    """``lister(db, tenant_id, connection_name)``: that connection's addresses."""
    _LISTER[:] = [lister]


def require_listed(
    db: Any, tenant_id: UUID, connection_name: str, asked: Mapping[str, object]
) -> None:
    if ADDRESS_KEY not in asked:
        return
    address = asked[ADDRESS_KEY]
    if not _LISTER or address not in _LISTER[0](db, tenant_id, connection_name):
        raise NotListed("that address is no listed device of this connection")


__all__ = ["ADDRESS_KEY", "NotListed", "install_device_list", "require_listed"]
