"""The organisation's people, from the kernel's own role grants."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel import access_holds
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_rights import roles_with
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_approvals.registry import line_manager_sources


class KernelPeople:
    """`People` for one tenant. Only active people with no hold on them count.

    A line manager is known only from a declared source. With none, a
    line-manager step takes the process's fallback approver setting.
    """

    def __init__(self, db: Session, tenant_id: UUID) -> None:
        self._db = db
        self._tenant_id = tenant_id

    def _person(self, person_id: UUID) -> Party | None:
        if access_holds.current(self._db, self._tenant_id, person_id) is not None:
            return None
        return self._db.scalars(
            select(Party).where(
                Party.id == person_id,
                Party.tenant_id == self._tenant_id,
                Party.party_type == PartyType.person,
                Party.is_active.is_(True),
            )
        ).one_or_none()

    def person_exists(self, person_id: UUID) -> bool:
        return self._person(person_id) is not None

    def holds(self, person_id: UUID, permission: str) -> bool:
        # Imported here: a platform-only assembly imports this package without
        # the kernel's request machinery.
        from dotmac_kernel.deps import authorize_party

        party = self._person(person_id)
        tenant = self._db.get(Tenant, self._tenant_id)
        if party is None or tenant is None:
            return False
        return authorize_party(self._db, tenant=tenant, party=party, code=permission)

    def role_members(self, role: str) -> frozenset[UUID] | None:
        role_id = self._db.scalars(
            select(Role.id).where(Role.tenant_id == self._tenant_id, Role.slug == role)
        ).one_or_none()
        if role_id is None:
            return None
        return frozenset(
            self._db.scalars(
                select(Party.id)
                .join(PartyRoleGrant, PartyRoleGrant.party_id == Party.id)
                .where(
                    PartyRoleGrant.role_id == role_id,
                    Party.tenant_id == self._tenant_id,
                    Party.party_type == PartyType.person,
                    Party.is_active.is_(True),
                )
            )
        ) - access_holds.held(self._db, self._tenant_id)

    def role_holds(self, role: str, permission: str) -> bool:
        return role in roles_with(self._db, self._tenant_id, permission)

    def holders(self, permission: str) -> frozenset[UUID]:
        found: frozenset[UUID] = frozenset()
        active_permissions().require(permission)  # a typo is no empty answer
        for role in roles_with(self._db, self._tenant_id, permission):
            found |= self.role_members(role) or frozenset()
        return found

    def line_above(self, person_id: UUID) -> tuple[UUID, ...]:
        for source in line_manager_sources():
            line = source.line_above(self._db, self._tenant_id, person_id)
            if line:
                return line
        return ()
