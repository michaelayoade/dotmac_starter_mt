"""OLT CLI connector: fixed typed reads over one SSH session each."""

from __future__ import annotations

from dotmac_connector_olt_cli.plugin import (
    CONNECTOR_KEY,
    MANIFEST,
    PLUGIN,
    VERSION,
    OltCliPlugin,
)
from dotmac_connector_olt_cli.transport import TransportError

__version__ = VERSION

__all__ = [
    "CONNECTOR_KEY",
    "MANIFEST",
    "PLUGIN",
    "VERSION",
    "OltCliPlugin",
    "TransportError",
    "__version__",
]
