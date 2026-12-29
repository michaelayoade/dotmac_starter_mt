"""The groups a survey can be sent to: asked of whoever knows groups
(``template_studio_link``)."""

from __future__ import annotations

from typing import Final

#: Gives an object with ``choices(db, tenant_id)`` and
#: ``members(db, tenant_id, chosen)``; ``members`` is ``None`` for a gone group.
GROUPS: Final = "surveys.groups"

__all__ = ["GROUPS"]
