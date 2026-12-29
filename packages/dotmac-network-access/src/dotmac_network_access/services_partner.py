"""What services asks of logins, where services is composed. Services may not
import this module, so the object is handed to it at its point."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.module_choice import left_behind
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_network_access.logins import (
    draft_login,
    hand_over,
    retire,
    revive,
)
from dotmac_network_access.models import AccessLogin
from dotmac_network_access.settings import login_name, wanted

#: ``(db, tenant_id, customer_id) -> the customer's number``, from whoever
#: keeps customers.
CUSTOMER_NUMBERS_POINT = "network_access.customer_numbers"


def _customer_number(db: Session, tenant_id: UUID, customer_id: UUID) -> str:
    try:
        entries = active_contributions(CUSTOMER_NUMBERS_POINT)
    except ContributionError:
        return ""
    for entry in entries:
        if isinstance(entry, Partner) and callable(entry.target):
            return str(entry.target(db, tenant_id, customer_id) or "")
    return ""


class ForServices:
    def lacking(
        self, db: Session, tenant_id: UUID, service_ref: str, kind: str
    ) -> bool:
        return wanted(db, tenant_id, kind) and not db.scalar(
            select(AccessLogin.id).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == service_ref,
            )
        )

    def made(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        service_ref: str,
        number: str,
        kind: str,
        customer_id: UUID,
        former_refs: Sequence[str],
    ) -> None:
        if not wanted(db, tenant_id, kind):
            return
        if db.scalar(
            select(AccessLogin.id).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == service_ref,
            )
        ):
            return
        if revive(
            db,
            tenant_id=tenant_id,
            service_ref=service_ref,
            former_refs=former_refs,
        ):
            return
        name = login_name(
            db,
            tenant_id,
            number or service_ref[:8],
            _customer_number(db, tenant_id, customer_id),
        )
        draft_login(db, tenant_id=tenant_id, service_ref=service_ref, name=name)


def ended(db: Session, tenant_id: UUID, service_refs: Sequence[str]) -> None:
    """These services ended: their own logins, and no others, are retired."""
    live = db.scalars(
        select(AccessLogin.service_ref).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.retired_at.is_(None),
            AccessLogin.service_ref.in_(list(service_refs)),
        )
    ).all()
    for service_ref in live:
        retire(db, tenant_id=tenant_id, service_ref=str(service_ref))


def _last_changed(*moments: datetime | None) -> datetime | None:
    return max((found for found in moments if found is not None), default=None)


def older_than(
    db: Session, tenant_id: UUID, since: Mapping[str, datetime]
) -> tuple[list[str], list[str]]:
    """Of the services that changed hands at ``since``, those whose password is
    older than that, and those of which no date of it is held."""
    rows = db.execute(
        select(
            AccessLogin.service_ref,
            AccessLogin.login_changed_at,
            AccessLogin.old_form_changed_at,
        ).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.retired_at.is_(None),
            AccessLogin.service_ref.in_(list(since)),
        )
    ).all()
    older: list[str] = []
    undated: list[str] = []
    for ref, changed, old_form in rows:
        last = _last_changed(changed, old_form)
        if last is None:
            undated.append(str(ref))
        elif last < since[str(ref)]:
            older.append(str(ref))
    return older, undated


def handed_over(
    db: Session, tenant_id: UUID, service_ref: str, since: datetime | None = None
) -> None:
    """``since``: the change of hands was missed then. A login retired, given a
    password since, or with no date of its password, is left alone."""
    if since is not None and not db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == service_ref,
            AccessLogin.retired_at.is_(None),
            or_(
                AccessLogin.login_changed_at.is_not(None),
                AccessLogin.old_form_changed_at.is_not(None),
            ),
            or_(
                AccessLogin.login_changed_at.is_(None),
                AccessLogin.login_changed_at < since,
            ),
            or_(
                AccessLogin.old_form_changed_at.is_(None),
                AccessLogin.old_form_changed_at < since,
            ),
        )
    ):
        return
    hand_over(db, tenant_id=tenant_id, service_ref=service_ref)


def _said_when_switched_off(
    db: Session, tenant_id: UUID, schemas: frozenset[str]
) -> list[str]:
    """For the preview of switching network access off."""
    if AccessLogin.__table__.schema not in schemas:
        return []
    return [
        "A service handed over while it is off keeps the old password on the "
        "sign-in server until it is on again"
    ]


left_behind(_said_when_switched_off)


__all__ = ["CUSTOMER_NUMBERS_POINT", "ForServices"]
