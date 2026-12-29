"""Where the screens and the worker get the installed connectors."""

from __future__ import annotations

from collections.abc import Callable

from dotmac_integration.discovery import ConnectorRegistry, discover

_source: Callable[[], ConnectorRegistry] = discover


def install_connector_source(source: Callable[[], ConnectorRegistry] | None) -> None:
    """An application (or a test) names its set; ``None`` restores discovery."""
    global _source
    _source = discover if source is None else source


def connector_registry() -> ConnectorRegistry:
    return _source()
