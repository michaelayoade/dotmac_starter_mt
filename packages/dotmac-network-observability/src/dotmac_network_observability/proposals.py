"""Serious alarms, offered to whoever keeps outages."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select

from dotmac_network_observability import settings
from dotmac_network_observability.contracts import AlertState
from dotmac_network_observability.models import Alert

_NAME: Final = "Alarm on {}"


class Proposals:
    def standing(
        self, db: Any, tenant_id: UUID, now: datetime
    ) -> list[tuple[str, str, str, str]]:
        """``(alarm, device, summary, severity)`` of each open serious alarm
        that hangs under no other and has stood a little while."""

        def said(spec: Any) -> Any:
            return resolve_value(db, settings.DOMAIN, spec.key, tenant_id=tenant_id)

        if not said(settings.PROPOSE_OUTAGES):
            return []
        serious = {
            word.strip().lower() for word in str(said(settings.SERIOUS)).split(",")
        }
        since = now - timedelta(seconds=int(said(settings.TELL_AFTER)))
        rows = db.scalars(
            select(Alert).where(
                Alert.tenant_id == tenant_id,
                Alert.state == AlertState.OPEN.value,
                Alert.under_id.is_(None),
                Alert.opened_at <= since,
            )
        )
        return [
            (
                str(row.id),
                row.subject_ref,
                _NAME.format(row.subject_ref),
                row.severity,
            )
            for row in rows
            # a trouble is named by a sentence, not by a device
            if row.severity.lower() in serious
            and not row.rule_ref.startswith("troubles:")
        ]
