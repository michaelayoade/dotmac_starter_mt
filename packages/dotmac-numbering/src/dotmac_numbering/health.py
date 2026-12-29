"""On the health page: series that give no number until a person has said the
last one given before a restore (D-1936). Nothing else says so before a
document is refused."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.app_keys import last_restore
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_numbering import admin

_NAME = "Series that give no number after a restore"


def _held_series(context: HealthContext) -> list[HealthLine]:
    if context.tenant_id is None:
        return []
    held: list[str] = []
    # never restored: one question and no more
    if last_restore(context.db) is not None:
        scope = TenantScope(context.tenant_id)
        held = [
            name
            for code, name in admin.all_series(context.db, scope=scope)
            if admin.asked_after_restore(context.db, scope=scope, series_code=code)
        ]
    if not held:
        return [HealthLine(_NAME, "0", WORKING)]
    return [HealthLine(_NAME, f"{len(held)}: {', '.join(held)}", NOT_WORKING)]


HELD_SERIES = HealthSection(
    code="numbering.held_series",
    title=LocalizedText("numbering.health.held", "Document numbering"),
    read=_held_series,
    alarm="workday",
)

__all__ = ["HELD_SERIES"]
