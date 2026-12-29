"""What the integrator itself still has under way on a connection."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import Partner

from dotmac_integration import checks, outstanding
from dotmac_integration.held_calls import held_calls_of
from dotmac_integration.ingress import RECEIVED_WHILE_PAUSED
from dotmac_integration.planes import installations, receipts
from dotmac_integration.provisioning import TenantProvisionOperation

_OPEN_CHANGES: Final = ("planned", "applying", "reconciliation_required")


class _Holder:
    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        held = installations(tenant_id)
        installation = db.execute(
            sa.select(held).where(held.id == connection_id, held.tenant_id == tenant_id)
        ).scalar_one_or_none()
        if installation is None:
            return []

        def count(table: Any, *where: Any) -> int:
            query = sa.select(sa.func.count()).select_from(table)
            return int(
                db.scalar(
                    query.where(
                        table.tenant_id == tenant_id,
                        table.installation_id == connection_id,
                        *where,
                    )
                )
                or 0
            )

        inbox = receipts(tenant_id)
        return [
            (
                "messages and sends waiting",
                sum(number for _, number in outstanding.waiting(db, installation)[0]),
                "",
            ),
            (
                "changes to equipment not finished",
                count(
                    TenantProvisionOperation,
                    TenantProvisionOperation.state.in_(_OPEN_CHANGES),
                ),
                "",
            ),
            (
                "notices received and not applied",
                count(
                    inbox,
                    sa.or_(
                        inbox.state.in_(("verified", "processing", "retryable")),
                        inbox.error_code == RECEIVED_WHILE_PAUSED,
                    ),
                    # A change list's records are kept by their sender: a
                    # connection that is off applies none, and a wrong one
                    # must still be retired (D-1154).
                    inbox.event_type.not_like("app.feed.%"),
                ),
                "",
            ),
            ("calls not checked yet", count(held_calls_of(tenant_id)), ""),
            (
                "abilities that still have it chosen",
                sum(
                    1
                    for chosen in checks.providers(db, tenant_id).values()
                    if chosen == str(connection_id)
                ),
                "",
            ),
        ]


HOLDS_CONNECTIONS: Final = Partner("integration", _Holder())
