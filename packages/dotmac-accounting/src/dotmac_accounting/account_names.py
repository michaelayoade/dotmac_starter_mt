"""What the books call an account, for a page that shows which one applies."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_accounting.models import Account


class _Names:
    def names(self, db: Session, tenant_id: UUID, ids: Iterable[str]) -> dict[str, str]:
        wanted = []
        for one in ids:
            try:
                wanted.append(UUID(one))
            except ValueError:
                continue
        return {
            str(key): f"{code} {name}"
            for key, code, name in db.execute(
                select(Account.id, Account.code, Account.name).where(
                    Account.tenant_id == tenant_id, Account.id.in_(wanted)
                )
            )
        }

    def choices(
        self, db: Session, tenant_id: UUID, also: Iterable[UUID]
    ) -> list[tuple[str, str]]:
        """The accounts in use, and those ``also`` named already."""
        return [
            (str(key), f"{code} {name}")
            for key, code, name in db.execute(
                select(Account.id, Account.code, Account.name)
                .where(
                    Account.tenant_id == tenant_id,
                    or_(Account.is_active.is_(True), Account.id.in_(list(also))),
                )
                .order_by(Account.code)
            )
        ]


CONTRIBUTION = Contribution("inventory.account_names", Partner("accounting", _Names()))
