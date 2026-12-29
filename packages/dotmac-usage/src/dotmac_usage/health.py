"""App health: how far the kept session reports were read. A reading that stands
still looks like an access server that said nothing, and every month waits."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_usage.counting import read_place

#: A reading this far behind holds up the months.
_BEHIND: Final = timedelta(days=1)


def _lines(context: HealthContext) -> list[HealthLine]:
    read = read_place(context.db, context.tenant_id)
    if read is None:  # no reports are read here
        return []
    state = NOT_WORKING if datetime.now(UTC) - read > _BEHIND else WORKING
    return [
        HealthLine("Use is read up to", f"{read:%Y-%m-%d %H:%M} UTC", state, since=read)
    ]


SECTION: Final = HealthSection(
    "usage.reading",
    LocalizedText("usage.health.reading", "Reading of use"),
    _lines,
    order=76,
    alarm="workday",
)

__all__ = ["SECTION"]
