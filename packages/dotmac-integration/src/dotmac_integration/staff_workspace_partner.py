"""The map's background for `staff_workspace`: the tile supplier connected on
the connections page."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_integration.live import NotConnected, live_client

TILES = "map.tiles.v1"


def tile_source(db: Any, tenant_id: UUID) -> Any:
    """The connected supplier; None where none is connected."""
    try:
        return live_client(db, tenant_id, TILES).client
    except NotConnected:
        return None
