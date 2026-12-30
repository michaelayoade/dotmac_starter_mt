"""What network access asks when a login changes hands: the former holder's
session is ended once the sign-in server has the new password."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_network_control import desired


class FormerHolder:
    def changed_hands(
        self, db: Session, tenant_id: UUID, login_id: UUID, secret_version: int
    ) -> None:
        desired.changed_hands(db, tenant_id, login_id, secret_version)

    def ends_itself(self, db: Session, tenant_id: UUID, login_id: UUID) -> bool:
        return desired.ends_itself(db, tenant_id, login_id)


__all__ = ["FormerHolder"]
