"""What an operator asked for and the signer has yet to sign.

The web app only writes a request, with who asked. The signer checks that
person again and then issues or withdraws.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_licensing.models import Licence, LicenceRequest
from dotmac_licensing.ports import LicensingError

ISSUE = "issue"
REVOKE = "revoke"


def _open(db: Session, *where: Any) -> LicenceRequest | None:
    return db.execute(
        select(LicenceRequest).where(LicenceRequest.done_at.is_(None), *where)
    ).scalar_one_or_none()


def request_issue(
    db: Session, *, allocation_ref: str, terms: Mapping[str, Any], requested_by: str
) -> LicenceRequest:
    if not allocation_ref or not requested_by:
        raise LicensingError("name the allocation and who asks")
    if _open(db, LicenceRequest.allocation_ref == allocation_ref):
        raise LicensingError("that allocation is already waiting to be signed")
    row = LicenceRequest(
        kind=ISSUE,
        allocation_ref=allocation_ref,
        terms=dict(terms),
        requested_by=requested_by,
    )
    db.add(row)
    db.flush()
    return row


def request_revoke(
    db: Session, *, licence_id: UUID, reason: str, requested_by: str
) -> LicenceRequest:
    if not reason.strip():
        raise LicensingError("say why")
    if db.get(Licence, licence_id) is None:
        raise LicensingError("there is no such licence")
    if _open(db, LicenceRequest.licence_id == licence_id):
        raise LicensingError("that licence is already waiting to be withdrawn")
    row = LicenceRequest(
        kind=REVOKE,
        licence_id=licence_id,
        terms={"reason": reason.strip()[:200]},
        requested_by=requested_by,
    )
    db.add(row)
    db.flush()
    return row


def waiting(db: Session) -> tuple[LicenceRequest, ...]:
    """Unsigned requests, oldest first; locked."""
    return tuple(
        db.execute(
            select(LicenceRequest)
            .where(LicenceRequest.done_at.is_(None))
            .order_by(LicenceRequest.requested_at, LicenceRequest.id)
            .with_for_update()
        ).scalars()
    )


def recent(db: Session, limit: int = 20) -> tuple[LicenceRequest, ...]:
    return tuple(
        db.execute(
            select(LicenceRequest)
            .order_by(LicenceRequest.requested_at.desc())
            .limit(limit)
        ).scalars()
    )


def done(db: Session, row: LicenceRequest, failure: str = "") -> None:
    row.done_at = datetime.now(UTC)
    row.failure = failure[:200] or None
    db.flush()
