"""Devices of services that ended and were not heard of."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import select

from dotmac_pon_access.events import OUT_STATES, mark_service_ended
from dotmac_pon_access.models import Ont

#: ``ended(db, tenant_id, refs) -> set of refs``, from who keeps the services.
ENDED_SERVICES_POINT: Final = "pon_access.ended_services"


def catch_up_ended_services(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        out = [
            ref
            for ref in db.scalars(
                select(Ont.service_subject_ref)
                .where(
                    Ont.tenant_id == tenant_id,
                    Ont.state.in_(OUT_STATES),
                    Ont.service_ended_at.is_(None),
                    Ont.service_subject_ref.is_not(None),
                )
                .distinct()
            )
            if ref
        ]
        ended: set[str] = set()
        for entry in active_contributions(ENDED_SERVICES_POINT) if out else ():
            ended |= entry.target.ended(db, tenant_id, out)  # type: ignore[attr-defined]
        for ref in ended:
            mark_service_ended(db, tenant_id, ref)
    return JobOutcome(counters={"services": len(ended)})


__all__ = ["ENDED_SERVICES_POINT", "catch_up_ended_services"]
