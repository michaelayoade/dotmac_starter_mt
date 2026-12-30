"""Declaring an outage from an alarm, under the right to change outages."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_network_assurance.definitions import INCIDENT_WRITE, shown
from dotmac_network_assurance.outages import (
    covering,
    declare_from_alarm,
    device_names,
    names_a_device,
)

#: Its entries' targets are ``(db, tenant_id, device_ref) -> str``: what kind of
#: place the device is at, in words a customer may read, or "".
PLACE_OF: Final = "network_assurance.place_of"


class FromAlarm:
    def may(self, ctx: ListContext) -> bool:
        return ctx.can(INCIDENT_WRITE)

    def name(self, ctx: ListContext, device_ref: str) -> str:
        try:
            entries = active_contributions(PLACE_OF)
        except ContributionError:
            return ""
        names = device_names(ctx.db, ctx.tenant_id, [device_ref])
        for entry in entries:
            said = entry.target(ctx.db, ctx.tenant_id, device_ref)  # type: ignore[attr-defined]
            if said and not names_a_device(said, names):
                return str(said)
        return ""

    def shows(self, ctx: ListContext, device_ref: str) -> list[tuple[Any, str]]:
        rows = shown(ctx.db, ctx.tenant_id, [device_ref])
        found = covering(ctx.db, ctx.tenant_id, device_ref)
        if found is not None:
            word = LocalizedText("network_assurance.shown.covered", "Already covered")
            rows.append((word, f"{found.code}: {found.summary}"))
        return rows

    def declare(
        self,
        ctx: ListContext,
        *,
        alert_id: UUID,
        device_ref: str,
        severity: str,
        words: str,
        since: datetime,
    ) -> str:
        """ "" when declared, else why not: ``unnamed`` or ``covered``."""
        said = words.strip()[:240]
        if not said or names_a_device(
            said, device_names(ctx.db, ctx.tenant_id, [device_ref])
        ):
            return "unnamed"
        made = declare_from_alarm(
            ctx.db,
            tenant_id=ctx.tenant_id,
            alert_id=alert_id,
            device_ref=device_ref,
            severity=severity,
            summary=said,
            actor_ref=ctx.actor_id,
            since=since,
            now=ctx.now,
        )
        return "" if made is not None else "covered"
