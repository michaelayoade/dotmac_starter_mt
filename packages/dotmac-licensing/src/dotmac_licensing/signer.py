"""Signs what operators asked for. Run by the app's signer process, never by the
web app."""

from __future__ import annotations

import base64
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotmac_kernel.signing_key import SealedSigningKey, approver_problem, public_bytes
from sqlalchemy.orm import Session

from dotmac_licensing import requests, service, settings
from dotmac_licensing.host import Grants
from dotmac_licensing.models import LicenceRequest

_LOG = logging.getLogger("dotmac.licence_signer")
LICENCE_KEY: Final = SealedSigningKey(
    "licensing.licence_key", settings.KEY, settings.PUBLIC_KEY
)


def key_id_of(public: bytes) -> str:
    return "lk-" + hashlib.sha256(public).hexdigest()[:16]


def public_text(public: bytes) -> str:
    """As an installation's keyring takes it."""
    return base64.urlsafe_b64encode(public).decode().rstrip("=")


class _Signer:
    def __init__(self, key: Ed25519PrivateKey) -> None:
        self._key = key
        self.key_id = key_id_of(public_bytes(key))
        self.public_key_b64 = public_text(public_bytes(key))

    def sign(self, payload: bytes) -> bytes:
        return self._key.sign(payload)


def _carry_out(
    db: Session, row: LicenceRequest, signer: _Signer, grants: Grants
) -> str:
    command = f"licence-request:{row.id}"
    if row.kind == requests.ISSUE:
        if service.has_licence(db, str(row.allocation_ref)):
            raise ValueError("This allocation has a licence already")
        service.issue_licence(
            db,
            service.IssueCommand(
                command,
                grants.grant(db, str(row.allocation_ref), row.terms),
                actor_ref=row.requested_by,
            ),
            signers=(signer,),
        )
        return ""
    assert row.licence_id is not None
    service.revoke_licence(
        db,
        service.RevokeCommand(
            command,
            row.licence_id,
            reason=str(row.terms.get("reason", "")),
            actor_ref=row.requested_by,
        ),
    )
    service.publish_revocation_list(
        db,
        command_id=f"{command}:list",
        signers=(signer,),
        actor_ref=row.requested_by,
    )
    return ""


def sign_waiting(db: Session, grants: Grants, *, per_hour: int) -> int:
    """Carry out what waits; returns how many were signed."""
    waiting = requests.waiting(db)
    if not waiting:
        return 0
    signer = _Signer(LICENCE_KEY.load(db))
    since = datetime.now(UTC) - timedelta(hours=1)
    left = per_hour - sum(
        1
        for row in requests.recent(db, per_hour + len(waiting))
        if row.done_at and row.failure is None and row.done_at >= since
    )
    signed = 0
    for row in waiting:
        if problem := approver_problem(db, row.requested_by):
            requests.done(db, row, f"not signed: {problem}")
            continue
        if signed >= left:
            _LOG.error("more than %d licences in an hour: the rest wait", per_hour)
            break
        try:
            with db.begin_nested():
                _carry_out(db, row, signer, grants)
        except ValueError as refused:
            requests.done(db, row, str(refused))
            continue
        requests.done(db, row)
        signed += 1
    return signed
