"""The last light seen from a service's device, for "Check my connection".

For the point ``services.connection_facts``.

Only what is already recorded: nothing is asked of equipment. ``words`` are for
staff and name no device or address; a customer is told from ``code`` and
``state``. Nothing recorded is no answer, never "fine".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_pon_access.models import DesiredService, Ont, PonObservation
from dotmac_pon_access.signals import STATE


def facts(
    db: Session,
    tenant_id: UUID,
    *,
    service_id: UUID,
    refs: Sequence[str],
    own_refs: Sequence[str],
    now: datetime,
    quiet_minutes: int,
) -> list[dict[str, object]]:
    # a unit that serves another service too is not this one's to speak for
    others = select(DesiredService.ont_id).where(
        DesiredService.tenant_id == tenant_id,
        DesiredService.service_ref != str(service_id),
        DesiredService.ended_at.is_(None),
        DesiredService.ont_id.is_not(None),
    )
    seen = db.execute(
        select(PonObservation.value, PonObservation.observed_at)
        .join(
            Ont,
            (Ont.tenant_id == PonObservation.tenant_id)
            & (Ont.serial_number == PonObservation.subject_ref),
        )
        .join(
            DesiredService,
            (DesiredService.tenant_id == Ont.tenant_id)
            & (DesiredService.ont_id == Ont.id),
        )
        .where(
            PonObservation.tenant_id == tenant_id,
            PonObservation.observation_kind == STATE,
            DesiredService.service_ref == str(service_id),
            DesiredService.ended_at.is_(None),
            Ont.id.not_in(others),
        )
        .order_by(PonObservation.observed_at.desc())
        .limit(1)
    ).first()
    if seen is None:
        return []
    value, at = seen
    old = at.replace(tzinfo=None) < (now - timedelta(minutes=quiet_minutes)).replace(
        tzinfo=None
    )
    return [
        {
            "code": "signal",
            "state": "unknown" if old else "good" if value == "online" else "bad",
            "words": "Signal seen" if value == "online" else "No signal",
            "at": at,
        }
    ]


__all__ = ["facts"]
