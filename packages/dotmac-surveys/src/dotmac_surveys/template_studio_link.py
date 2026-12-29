"""Surveys with template studio: its groups of people can be invited."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_template_studio.notices import group_choices, recipient_source
from sqlalchemy.orm import Session

from dotmac_surveys.screens.group_source import GROUPS


class _Groups:
    def choices(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        return group_choices(db, tenant_id)

    def members(
        self, db: Session, tenant_id: UUID, chosen: str
    ) -> Iterable[UUID] | None:
        kind, _, record = chosen.partition(":")
        source = recipient_source(kind)
        if source is None or source.members is None:
            return None
        return source.members(db, tenant_id, UUID(record))


module = ModuleManifest(
    code="surveys_groups",
    version="0.1.0",
    joins=("surveys", "template_studio"),
    effects=("none",),
    contributions=(Contribution(GROUPS, Partner("surveys_groups", _Groups())),),
)

__all__ = ["module"]
