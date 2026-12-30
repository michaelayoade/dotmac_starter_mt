"""Where other modules add to the team queues."""

from __future__ import annotations

from typing import Final

#: Whoever keeps teams: a ``Partner`` whose target answers
#: ``choices(db, tenant_id) -> [(id, name)]`` and
#: ``members(db, tenant_id, team_id) -> [person]``. Only modules that are on.
TEAM_POINT: Final = "inbox_operations.teams"

#: Whoever keeps departments: a ``Partner`` whose target answers
#: ``head(db, tenant_id, department_id) -> person or None``.
HEADS_POINT: Final = "inbox_operations.department_heads"

__all__ = ["HEADS_POINT", "TEAM_POINT"]
