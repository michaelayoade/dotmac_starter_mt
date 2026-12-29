"""The second sign-in step of the control plane's operators.

The same rules as `second_factor`, on the operators' own tables: a password alone
makes no session, enrolment needs an enrolment code or a recovery code, each try
is counted under the operator's row lock, each code works once. For operators
the step is always required and no device is remembered.

Nothing here commits, and the caller MUST commit after a refusal.

The first enrolment code, and a reset after a lost phone, come from whoever runs
the server:

    python -m dotmac_kernel.platform_second_factor enrolment-code|reset \\
        --email <address> [--apply]
"""

from __future__ import annotations

import argparse
import base64
import secrets
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Connection, delete, func, select, update
from sqlalchemy.orm import Session

from dotmac_kernel import settings_crypto
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models_platform import (
    PlatformAdmin,
    PlatformSecondFactor,
    PlatformSecondFactorRecoveryCode,
    PlatformSecondStepTicket,
    PlatformSession,
)
from dotmac_kernel.person_sealed import (
    PersonSecretError,
    open_person_secret,
    reseal_person_secret,
    seal_person_secret,
)
from dotmac_kernel.second_factor import (
    ATTEMPTS,
    CODE_MINUTES,
    LOCK_MINUTES,
    PURPOSE,
    RECOVERY_CODE_COUNT,
    Check,
    Ticket,
    _normalise,
    _ticket_hash,
    code_hash,
    matching_step,
    new_code,
)
from dotmac_kernel.security import hash_token
from dotmac_kernel.sessions import aware
from dotmac_kernel.settings_resolver import resolve


def _bound(admin_id: UUID) -> dict:
    return {
        "purpose": PURPOSE,
        "plane": "platform",
        "subject_id": admin_id,
        "organisation_id": None,
    }


def _stamp(db: Session, admin_id: UUID) -> str:
    """Changes with the password."""
    stored = db.scalar(
        select(PlatformAdmin.password_hash).where(PlatformAdmin.id == admin_id)
    )
    return hash_token(f"2s-stamp:{stored or ''}")


def _factor(
    db: Session, admin_id: UUID, *, lock: bool = False
) -> PlatformSecondFactor | None:
    query = select(PlatformSecondFactor).where(
        PlatformSecondFactor.admin_id == admin_id
    )
    if lock:
        query = query.with_for_update()
    return db.scalars(query.execution_options(populate_existing=True)).first()


def enrolled(db: Session, admin_id: UUID) -> bool:
    row = _factor(db, admin_id)
    return row is not None and row.confirmed_at is not None


def _count(db: Session, row: PlatformSecondFactor) -> Check | None:
    """Count one try BEFORE it is checked. A password change clears the count."""
    now = datetime.now(UTC)
    stamp = _stamp(db, row.admin_id)
    if row.stamp != stamp:
        row.stamp, row.failed_attempts, row.locked_until = stamp, 0, None
    if row.locked_until is not None and aware(row.locked_until) > now:
        left = (aware(row.locked_until) - now).total_seconds()
        return Check("locked", max(int(left), 1))
    tries = (row.failed_attempts or 0) + 1
    if tries >= resolve(db, ATTEMPTS, tenant_id=None):
        minutes = resolve(db, LOCK_MINUTES, tenant_id=None)
        row.locked_until = now + timedelta(minutes=minutes)
        tries = 0
    row.failed_attempts = tries
    db.flush()
    return None


def check(db: Session, admin_id: UUID, code: str, *, recovery: bool = True) -> Check:
    """An authenticator code, or one unused recovery code."""
    row = _factor(db, admin_id, lock=True)
    if row is None or row.confirmed_at is None or row.sealed_value is None:
        return Check("refused")
    locked = _count(db, row)
    if locked:
        return locked
    try:
        secret = open_person_secret(row.sealed_value, **_bound(admin_id))
    except PersonSecretError:
        return Check("unopenable")
    step = matching_step(secret, code)
    if step is not None and (row.last_step is None or row.last_step < step):
        row.last_step = step
        row.failed_attempts, row.locked_until = 0, None
        db.flush()
        return Check("totp")
    if recovery and len(_normalise(code)) == 10:
        spent = db.execute(
            update(PlatformSecondFactorRecoveryCode)
            .where(
                PlatformSecondFactorRecoveryCode.factor_id == row.id,
                PlatformSecondFactorRecoveryCode.code_hash
                == code_hash("mfa-recovery", code),
                PlatformSecondFactorRecoveryCode.used_at.is_(None),
            )
            .values(used_at=datetime.now(UTC))
            .returning(PlatformSecondFactorRecoveryCode.id)
            .execution_options(synchronize_session=False)
        ).first()
        if spent is not None:
            row.failed_attempts, row.locked_until = 0, None
            db.flush()
            return Check("recovery")
    return Check("refused")


def issue_ticket(db: Session, admin_id: UUID, kind: Ticket) -> str:
    """A random value stored only as a hash. A new enrolment code replaces the
    earlier one."""
    now = datetime.now(UTC)
    stale = PlatformSecondStepTicket.expires_at <= now
    if kind is Ticket.ENROLMENT_CODE:
        stale = stale | (PlatformSecondStepTicket.kind == kind.value)
    db.execute(
        delete(PlatformSecondStepTicket)
        .where(PlatformSecondStepTicket.admin_id == admin_id, stale)
        .execution_options(synchronize_session=False)
    )
    value = new_code() if kind is Ticket.ENROLMENT_CODE else secrets.token_urlsafe(32)
    minutes = resolve(db, CODE_MINUTES, tenant_id=None)
    db.add(
        PlatformSecondStepTicket(
            admin_id=admin_id,
            kind=kind.value,
            token_hash=_ticket_hash(value, kind),
            stamp=_stamp(db, admin_id),
            expires_at=now + timedelta(minutes=minutes),
        )
    )
    db.flush()
    return value


def ticket(
    db: Session, value: str, kinds: Sequence[Ticket]
) -> PlatformSecondStepTicket | None:
    if not value:
        return None
    for kind in kinds:
        row = db.scalars(
            select(PlatformSecondStepTicket)
            .where(
                PlatformSecondStepTicket.token_hash == _ticket_hash(value, kind),
                PlatformSecondStepTicket.kind == kind.value,
                PlatformSecondStepTicket.used_at.is_(None),
                PlatformSecondStepTicket.expires_at > datetime.now(UTC),
            )
            .execution_options(populate_existing=True)
        ).first()
        if row is not None and row.stamp == _stamp(db, row.admin_id):
            return row
    return None


def spend(db: Session, row: PlatformSecondStepTicket) -> bool:
    spent = db.execute(
        update(PlatformSecondStepTicket)
        .where(
            PlatformSecondStepTicket.id == row.id,
            PlatformSecondStepTicket.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC), sealed_value=None)
        .returning(PlatformSecondStepTicket.id)
        .execution_options(synchronize_session=False)
    ).first()
    return spent is not None


def enrolment_secret(db: Session, row: PlatformSecondStepTicket) -> str:
    db.refresh(row, with_for_update=True)
    if row.sealed_value is not None:
        return open_person_secret(row.sealed_value, **_bound(row.admin_id))
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    row.sealed_value = seal_person_secret(secret, **_bound(row.admin_id))
    db.flush()
    return secret


def confirm_enrolment(
    db: Session,
    row: PlatformSecondStepTicket,
    *,
    code: str,
    enrolment_code: str = "",
) -> list[str] | Check:
    admin_id = row.admin_id
    factor = _factor(db, admin_id, lock=True)
    if factor is None:
        factor = PlatformSecondFactor(
            admin_id=admin_id, stamp=_stamp(db, admin_id), failed_attempts=0
        )
        db.add(factor)
        db.flush()
    replacing = row.kind == Ticket.REENROL.value
    if (factor.confirmed_at is not None and not replacing) or row.sealed_value is None:
        return Check("refused")
    locked = _count(db, factor)
    if locked:
        return locked
    proof = None
    if row.kind == Ticket.ENROL.value:
        proof = ticket(db, enrolment_code, (Ticket.ENROLMENT_CODE,))
        if proof is None or proof.admin_id != admin_id:
            return Check("refused")
    elif not replacing:
        return Check("refused")
    try:
        secret = open_person_secret(row.sealed_value, **_bound(admin_id))
    except PersonSecretError:
        return Check("unopenable")
    step = matching_step(secret, code)
    if step is None or not spend(db, row):
        return Check("refused")
    if proof is not None and not spend(db, proof):
        return Check("refused")
    factor.sealed_value = seal_person_secret(secret, **_bound(admin_id))
    factor.confirmed_at = datetime.now(UTC)
    factor.last_step = step
    factor.failed_attempts, factor.locked_until = 0, None
    db.execute(
        delete(PlatformSecondFactorRecoveryCode)
        .where(PlatformSecondFactorRecoveryCode.factor_id == factor.id)
        .execution_options(synchronize_session=False)
    )
    codes: set[str] = set()
    while len(codes) < RECOVERY_CODE_COUNT:
        codes.add(new_code())
    for shown in codes:
        db.add(
            PlatformSecondFactorRecoveryCode(
                factor_id=factor.id, code_hash=code_hash("mfa-recovery", shown)
            )
        )
    db.flush()
    return sorted(codes)


def reset(db: Session, admin_id: UUID) -> None:
    """A lost phone: the authenticator, pending values and every session."""
    db.execute(
        delete(PlatformSecondStepTicket)
        .where(PlatformSecondStepTicket.admin_id == admin_id)
        .execution_options(synchronize_session=False)
    )
    row = _factor(db, admin_id, lock=True)
    if row is not None:
        db.execute(
            delete(PlatformSecondFactorRecoveryCode)
            .where(PlatformSecondFactorRecoveryCode.factor_id == row.id)
            .execution_options(synchronize_session=False)
        )
        db.delete(row)
    db.execute(
        update(PlatformSession)
        .where(
            PlatformSession.admin_id == admin_id,
            PlatformSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    db.flush()


class _Store:
    """Moves and drops the sealed keys when the app key changes."""

    _MODELS = (PlatformSecondFactor, PlatformSecondStepTicket)

    def rewrite(self, connection: Connection, active_key_id: str) -> int:
        moved = 0
        for model in self._MODELS:
            rows = connection.execute(
                select(model.id, model.admin_id, model.sealed_value).where(
                    model.sealed_value.is_not(None)
                )
            ).all()
            for row in rows:
                if settings_crypto.sealed_key_id(row.sealed_value) == active_key_id:
                    continue
                value = reseal_person_secret(row.sealed_value, **_bound(row.admin_id))
                connection.execute(
                    update(model).where(model.id == row.id).values(sealed_value=value)
                )
                moved += 1
        return moved

    def discard(self, connection: Connection, key_ids: Sequence[str] | None) -> int:
        dropped = 0
        for model in self._MODELS:
            rows = connection.execute(
                select(model.id, model.sealed_value).where(
                    model.sealed_value.is_not(None)
                )
            ).all()
            gone = [
                row.id
                for row in rows
                if key_ids is None
                or settings_crypto.sealed_key_id(row.sealed_value) in key_ids
            ]
            if gone:
                connection.execute(delete(model).where(model.id.in_(gone)))
                dropped += len(gone)
        return dropped


register_sealed_store(_Store())


def main(argv: Sequence[str] | None = None) -> int:
    from dotmac_kernel.session_runtime import resolve_database_runtime

    parser = argparse.ArgumentParser(prog="operator second step")
    parser.add_argument("command", choices=("enrolment-code", "reset"))
    parser.add_argument("--email", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    install_audit_actions(AuditActionRegistry.from_manifests(()))
    with resolve_database_runtime().platform_session() as db:
        admin_id = db.scalar(
            select(PlatformAdmin.id).where(
                func.lower(PlatformAdmin.email) == args.email.strip().lower(),
                PlatformAdmin.is_active.is_(True),
            )
        )
        if admin_id is None:
            print("refused: no active operator has that address", file=sys.stderr)
            return 2
        if not args.apply:
            print(f"dry run: {args.command} would apply to this operator")
            return 0
        if args.command == "enrolment-code":
            code = issue_ticket(db, admin_id, Ticket.ENROLMENT_CODE)
            action, message = (
                "second_step.code_issued",
                f"enrolment code (once, short-lived): {code}",
            )
        else:
            reset(db, admin_id)
            action, message = (
                "second_step.reset",
                "the second step is reset and the operator is signed out",
            )
        write_platform_audit_event(
            db,
            actor_admin_id=None,
            action=action,
            entity_type="platform_admin",
            entity_id=str(admin_id),
        )
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
