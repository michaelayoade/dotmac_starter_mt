"""Adding a server: a one-time code, the key it presents, a person's compare.

Flush only. The code is kept as a hash and works once, for fifteen minutes.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.app_keys import given_before_restore
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_deployment_control.models import ServerEnrolment
from dotmac_deployment_control.ports import DeploymentControlError

CODE_LIFETIME = timedelta(minutes=15)


def fingerprint(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def issue_code(db: Session, server_id: UUID) -> str:
    code = secrets.token_urlsafe(18)
    db.add(
        ServerEnrolment(
            server_id=server_id,
            code_hash=_hash(code),
            expires_at=datetime.now(UTC) + CODE_LIFETIME,
        )
    )
    db.flush()
    return code


def present_key(db: Session, code: str, public_key: str) -> UUID:
    """Use the code once and keep the key the server presented."""
    if len(base64.b64decode(public_key, validate=True)) != 32:
        raise ValueError("that is not a server key")
    row = db.execute(
        select(ServerEnrolment)
        .where(ServerEnrolment.code_hash == _hash(code))
        .with_for_update()
    ).scalar_one_or_none()
    expires = None if row is None else row.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if (
        row is None
        or expires is None
        or expires < datetime.now(UTC)
        # the row has no moment of its making
        or given_before_restore(db, expires - CODE_LIFETIME)
    ):
        raise DeploymentControlError("that code is not valid")
    row.code_hash = None
    row.public_key = public_key
    db.flush()
    return row.server_id


def presented_key(db: Session, server_id: UUID) -> str | None:
    row = db.get(ServerEnrolment, server_id)
    return None if row is None else row.public_key


def compared_key(db: Session, server_id: UUID, printed: str) -> str:
    """The presented key, if `printed` is exactly its full fingerprint."""
    presented = presented_key(db, server_id)
    if presented is None:
        raise DeploymentControlError("That server has not presented a key yet.")
    if printed.strip() != fingerprint(base64.b64decode(presented)):
        raise DeploymentControlError("The fingerprint does not match. Not confirmed.")
    return presented
