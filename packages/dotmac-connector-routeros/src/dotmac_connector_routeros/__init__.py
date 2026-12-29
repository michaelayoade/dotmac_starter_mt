"""RouterOS connector: typed reads, rows that carry an owner mark, one session."""

from __future__ import annotations

from dotmac_connector_routeros.plugin import (
    CONNECTOR_KEY,
    MANIFEST,
    PLUGIN,
    VERSION,
    ExportSink,
    RouterOsPlugin,
)

__version__ = VERSION

__all__ = [
    "CONNECTOR_KEY",
    "MANIFEST",
    "PLUGIN",
    "VERSION",
    "ExportSink",
    "RouterOsPlugin",
    "__version__",
]
