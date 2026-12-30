"""What is coming, beside the duties: a module that has dated things
contributes to ``compliance_reporting.calendar_entries`` a ``target`` with
``label``, ``right`` and ``days(db, tenant_id, first, last)`` giving
``(day, words)``. Only who holds ``right`` sees them, so ``right`` is the one
that shows every one of those records. A source that shows some readers fewer
says ``asks_viewer`` and is also given ``party_id`` and ``holds``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Session

ENTRIES_POINT: Final = "compliance_reporting.calendar_entries"
MOST: Final = 200

DAYS_AHEAD: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("compliance_reporting"),
    key="calendar.days_ahead",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days ahead the calendar shows visits, leave and the like",
    min_value=1,
    max_value=92,
)
register_specs([DAYS_AHEAD])


def coming(
    db: Session,
    tenant_id: UUID,
    *,
    today: date,
    holds: Callable[[str], bool],
    party_id: UUID | None = None,
) -> list[tuple[date, str, str]]:
    """``(day, kind, words)`` from today on, for what this person may see."""
    last = today + timedelta(days=int(resolve(db, DAYS_AHEAD, tenant_id=tenant_id)))
    found = [
        (day, str(source.label), words)
        for part in active_contributions(ENTRIES_POINT)
        if holds((source := part.target).right)  # type: ignore[attr-defined]
        for day, words in source.days(
            db,
            tenant_id,
            today,
            last,
            **(
                {"party_id": party_id, "holds": holds}
                if getattr(source, "asks_viewer", False)
                else {}
            ),
        )
    ]
    return sorted(found)[:MOST]
