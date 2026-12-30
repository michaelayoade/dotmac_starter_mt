"""A registered ONT is reached through its OLT."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_pon_access.models import Olt, Ont, PonPort


class OltFeeds:
    def proposals(self, sessions: Any, tenant_id: UUID) -> list[tuple[str, str, str]]:
        with sessions.transaction() as db:
            rows = db.execute(
                select(Olt.management_ref, Ont.serial_number)
                .join(PonPort, PonPort.olt_id == Olt.id)
                .join(Ont, Ont.pon_port_id == PonPort.id)
                .where(
                    Olt.tenant_id == tenant_id,
                    PonPort.tenant_id == tenant_id,
                    Ont.tenant_id == tenant_id,
                )
            ).all()
        return [(olt, serial, "physical") for olt, serial in rows]
