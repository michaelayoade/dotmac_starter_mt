"""Where exports are kept, on the health page."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_reporting.exports import _ports, export_ports_installed


def _lines(context: HealthContext) -> list[HealthLine]:
    if not export_ports_installed():
        return [HealthLine("Exports", "not set up", NOT_WORKING)]
    return [HealthLine("Exports", _ports().storage.code, WORKING)]


HEALTH_SECTION = HealthSection(
    "reporting.exports",
    LocalizedText("reporting.health.exports", "Exports kept on"),
    _lines,
    order=71,
)

__all__ = ["HEALTH_SECTION"]
