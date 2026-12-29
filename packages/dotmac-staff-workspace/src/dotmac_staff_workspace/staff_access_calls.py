"""What another module may do to a staff member's access: six narrow calls.

Asks no right for close, suspend and invite: who calls asks People's own right
first. The commands behind them ask none of their own, so they are not at the
front door one by one.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel import one_time_links
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import Party, Tenant
from sqlalchemy.orm import Session

from dotmac_staff_workspace.access.people import (
    connection_keys_in_use,
    role_slugs,
    send_link,
)
from dotmac_staff_workspace.access.service import (
    GrantOutcome,
    SystemClose,
    close_leaver,
    deactivate_user,
    grant_role,
)


class _StaffAccess:
    def close(
        self,
        db: Session,
        tenant: Tenant,
        actor: Party | SystemClose,
        *,
        party_id: UUID,
        deactivate: bool,
    ) -> bool:
        """The leaver road (``close_leaver``)."""
        return close_leaver(db, tenant, actor, party_id=party_id, deactivate=deactivate)

    def suspend(
        self, db: Session, tenant: Tenant, actor: Party, *, party_id: UUID
    ) -> None:
        """Switches the person off and ends their sessions; grants are kept. A
        Super administrator only by another one."""
        deactivate_user(db, tenant, actor, party_id=party_id, checked=False)

    def invite(
        self,
        db: Session,
        tenant: Tenant,
        actor: Party,
        party_id: UUID,
        *,
        sign_in_url: str,
    ) -> None:
        """The staff invitation; no password link."""
        send_link(
            db,
            tenant,
            actor,
            party_id,
            purpose=one_time_links.INVITATION,
            sign_in_url=sign_in_url,
        )

    def give(
        self,
        db: Session,
        tenant: Tenant,
        actor: Party,
        *,
        party_id: UUID,
        role_id: UUID,
    ) -> GrantOutcome:
        """``grant_role`` with all its refusals; no Super administrator, which
        needs a reason."""
        return grant_role(db, tenant, actor, party_id=party_id, role_id=role_id)

    def held(self, db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
        """The roles a person holds, also while switched off."""
        return role_slugs(db, tenant_id, party_id)

    def keys(self, db: Session, tenant_id: UUID) -> list[MachineCredential]:
        """Working keys made for a connection."""
        return connection_keys_in_use(db, tenant_id)


staff_access: Final = _StaffAccess()

__all__ = ["staff_access"]
