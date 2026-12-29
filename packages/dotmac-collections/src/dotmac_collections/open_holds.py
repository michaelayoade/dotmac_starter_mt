"""Where each account's access hold stands, for whoever missed the saying of it
(``collections.subject.access_hold.v1``). Only reads."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_collections.service import _models, _where_scope


class OpenHolds:
    def standing(self, db: Session, tenant_id: UUID) -> list[tuple[str, bool, int]]:
        """``(subject, held, version)`` of every subject that was ever said. A
        lifted hold is listed too: it may be the saying that was missed."""
        scope = TenantScope(tenant_id)
        model = _models(scope).subject_access
        rows = db.execute(
            _where_scope(
                select(model.subject_ref, model.state, model.version).where(
                    model.version.is_not(None)
                ),
                scope,
                model,
            )
        )
        return [(subject, state == "held", version) for subject, state, version in rows]


__all__ = ["OpenHolds"]
