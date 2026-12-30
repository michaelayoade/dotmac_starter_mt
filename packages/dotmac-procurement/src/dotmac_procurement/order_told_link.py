"""Which application a project came from, for the purchase orders told to it.
This file is the sending side's link to the integrator: the match it made is
read, and no order or number of the other application is."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections
from dotmac_integration.mapping import RecordLink
from dotmac_integration.planes import installations
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select

from dotmac_procurement import order_share

#: The integrator's kind for one project here and there.
_PROJECT: Final = "project"


def matches(
    db: Any, tenant_id: UUID, projects: set[UUID]
) -> dict[UUID, set[tuple[str, str]]]:
    links = db.execute(
        select(
            RecordLink.own_id, RecordLink.other_id, RecordLink.installation_id
        ).where(
            RecordLink.tenant_id == tenant_id,
            RecordLink.kind == _PROJECT,
            RecordLink.own_id.in_([str(one) for one in projects]),
            RecordLink.other_id.is_not(None),
            RecordLink.ended_at.is_(None),
        )
    ).all()
    applications: dict[UUID, str] = {}
    for installation_id in {row[2] for row in links}:
        installation = db.get(installations(tenant_id), installation_id)
        if installation is None:
            continue
        revision = connections.current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        applications[installation_id] = str(config.get("source_application") or "")
    found: dict[UUID, set[tuple[str, str]]] = {}
    for own, theirs, installation_id in links:
        if application := applications.get(installation_id):
            found.setdefault(UUID(own), set()).add((application, theirs))
    return found


order_share.install_matches(matches)

module: Final = ModuleManifest(
    code="procurement_orders_told",
    version="0.1.0",
    joins=("procurement", "integration"),
    effects=("none",),
)

__all__ = ["matches", "module"]
