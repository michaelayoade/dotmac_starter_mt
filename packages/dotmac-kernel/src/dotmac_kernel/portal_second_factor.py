"""The second sign-in step on a portal.

A customer switches it on for themselves; for a reseller or an installer a
setting says whether it is compulsory. Enrolling at sign-in needs a second
proof, a code somebody at the company gives; enrolling while signed in needs the
password again. Its own table, apart from staff.

Nothing here commits, and the caller's transaction MUST commit after a refusal,
or the count of wrong codes is lost.
"""

from __future__ import annotations

import base64
import logging
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Connection, select, update
from sqlalchemy.orm import Session

from dotmac_kernel import account_notices, second_factor, settings_crypto
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.models import PortalAccess, PortalSecondFactor, SecondStepTicket
from dotmac_kernel.person_sealed import (
    PersonSecretError,
    open_person_secret,
    reseal_person_secret,
    seal_person_secret,
)
from dotmac_kernel.security import hash_token
from dotmac_kernel.sessions import aware
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

logger = logging.getLogger(__name__)

PURPOSE = "second_factor.portal_totp"
_MAILED = "portal_enrol_mail"
_PLANE = "portal"


def _compulsory(audience: str) -> SettingSpec[bool]:
    label = f"Second sign-in step compulsory on the {audience} portal"
    return SettingSpec(
        domain=SettingDomain.auth,
        key=f"portal_{audience}_second_step_required",
        value_type=SettingValueType.boolean,
        # a contractor's person reads customers' addresses
        default=audience == "installer",
        label=label,
        description=label,
    )


#: A customer's is their own choice, so there is none for them.
REQUIRED = {a: _compulsory(a) for a in ("reseller", "installer")}
register_specs(list(REQUIRED.values()))


def required(db: Session, access: PortalAccess) -> bool:
    spec = REQUIRED.get(access.audience)
    return spec is not None and bool(resolve(db, spec, tenant_id=access.tenant_id))


def _bound(tenant_id: UUID, access_id: UUID) -> dict:
    return {
        "purpose": PURPOSE,
        "plane": _PLANE,
        "subject_id": access_id,
        "organisation_id": tenant_id,
    }


def _stamp(access: PortalAccess) -> str:
    return hash_token(f"portal-2s:{access.password_hash or ''}")


def _row(db: Session, access: PortalAccess) -> PortalSecondFactor | None:
    return db.scalars(
        select(PortalSecondFactor)
        .where(
            PortalSecondFactor.tenant_id == access.tenant_id,
            PortalSecondFactor.access_id == access.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _made(db: Session, access: PortalAccess) -> PortalSecondFactor:
    row = _row(db, access)
    if row is None:
        row = PortalSecondFactor(
            tenant_id=access.tenant_id,
            party_id=access.party_id,
            access_id=access.id,
            stamp=_stamp(access),
            failed_attempts=0,
        )
        db.add(row)
        db.flush()
    elif row.stamp != _stamp(access):
        row.stamp, row.failed_attempts, row.locked_until = _stamp(access), 0, None
        row.pending_hash = None
        if row.confirmed_at is None:
            row.sealed_value = None
    return row


def enrolled(db: Session, access: PortalAccess) -> bool:
    row = _row(db, access)
    return row is not None and row.confirmed_at is not None


def needed(db: Session, access: PortalAccess) -> bool:
    return enrolled(db, access) or required(db, access)


def _count(db: Session, row: PortalSecondFactor) -> bool:
    """Count one try before it is checked. False while locked."""
    now = datetime.now(UTC)
    if row.locked_until is not None and aware(row.locked_until) > now:
        return False
    tries = (row.failed_attempts or 0) + 1
    tenant_id = row.tenant_id
    if tries >= resolve(db, second_factor.ATTEMPTS, tenant_id=tenant_id):
        minutes = resolve(db, second_factor.LOCK_MINUTES, tenant_id=tenant_id)
        row.locked_until = now + timedelta(minutes=minutes)
        tries = 0
    row.failed_attempts = tries
    db.flush()
    return True


def _totp_step(row: PortalSecondFactor, code: str) -> int | None:
    if row.sealed_value is None:
        return None
    try:
        secret = open_person_secret(
            row.sealed_value, **_bound(row.tenant_id, row.access_id)
        )
    except PersonSecretError:
        return None
    step = second_factor.matching_step(secret, code)
    if step is None or (row.last_step is not None and row.last_step >= step):
        return None
    return step


def check(db: Session, access: PortalAccess, code: str) -> bool:
    """An authenticator code, or one unused recovery code."""
    row = _row(db, access)
    if row is None or row.confirmed_at is None or not _count(db, row):
        return False
    step = _totp_step(row, code)
    if step is None:
        typed = second_factor.code_hash("portal-recovery", code)
        held = list(row.recovery_hashes or [])
        if typed not in held:
            return False
        held.remove(typed)
        row.recovery_hashes = held
    else:
        row.last_step = step
    row.failed_attempts, row.locked_until = 0, None
    db.flush()
    return True


# ── The sign-in that waits ──────────────────────────────────────────────────


def pending(db: Session, access: PortalAccess) -> str:
    """One per access; a newer password sign-in replaces it."""
    row = _made(db, access)
    value = secrets.token_urlsafe(32)
    row.pending_hash = hash_token(value)
    row.pending_expires_at = datetime.now(UTC) + timedelta(
        minutes=resolve(db, second_factor.CODE_MINUTES, tenant_id=access.tenant_id)
    )
    db.flush()
    return value


def waiting(
    db: Session, *, tenant_id: UUID, audience: str, value: str
) -> PortalAccess | None:
    if not value:
        return None
    access = db.scalars(
        select(PortalAccess)
        .join(
            PortalSecondFactor,
            (PortalSecondFactor.tenant_id == PortalAccess.tenant_id)
            & (PortalSecondFactor.access_id == PortalAccess.id),
        )
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.is_active.is_(True),
            PortalSecondFactor.pending_hash == hash_token(value),
            PortalSecondFactor.pending_expires_at > datetime.now(UTC),
        )
    ).first()
    if access is None:
        return None
    row = _row(db, access)
    return access if row is not None and row.stamp == _stamp(access) else None


def spend(db: Session, access: PortalAccess) -> None:
    db.execute(
        update(PortalSecondFactor)
        .where(
            PortalSecondFactor.tenant_id == access.tenant_id,
            PortalSecondFactor.access_id == access.id,
        )
        .values(pending_hash=None, pending_expires_at=None)
        .execution_options(synchronize_session=False)
    )


# ── Enrolment ───────────────────────────────────────────────────────────────


def issue_code(db: Session, access: PortalAccess) -> str:
    """The second proof, given by somebody at the company. Shown once."""
    row = _made(db, access)
    value = second_factor.new_code()
    row.code_hash = second_factor.code_hash("portal-enrol", value)
    row.code_expires_at = datetime.now(UTC) + timedelta(
        minutes=resolve(db, second_factor.CODE_MINUTES, tenant_id=access.tenant_id)
    )
    db.flush()
    return value


def secret_to_show(db: Session, access: PortalAccess) -> str:
    """The key of an unfinished enrolment; never of a finished one."""
    row = _made(db, access)
    if row.confirmed_at is not None:
        raise ValueError("already enrolled")
    if row.sealed_value is not None:
        return open_person_secret(row.sealed_value, **_bound(row.tenant_id, access.id))
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    row.sealed_value = seal_person_secret(secret, **_bound(row.tenant_id, access.id))
    db.flush()
    return secret


def _mailed_hash(access: PortalAccess, code: str) -> str:
    return second_factor.code_hash(f"portal-enrol-mail:{access.id}", code)


def mail_code(db: Session, access: PortalAccess) -> None:
    """The second proof, to the portal's own sign-in address: its password was
    chosen through a link sent there. Nothing where no mail connection is on or
    the address changed lately (then the company's code); one at a time."""
    tenant_id = access.tenant_id
    if (
        not access.password_hash
        or not account_notices.mail_on(db, tenant_id)
        or account_notices.changed_lately(db, tenant_id, access.party_id)
    ):
        return
    now = datetime.now(UTC)
    waiting = db.scalar(
        select(SecondStepTicket.id)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == access.party_id,
            SecondStepTicket.kind == _MAILED,
            SecondStepTicket.stamp == _stamp(access),
            SecondStepTicket.used_at.is_(None),
            SecondStepTicket.expires_at > now,
        )
        .limit(1)
    )
    if waiting is not None:
        return
    until = now + timedelta(
        minutes=resolve(db, second_factor.CODE_MINUTES, tenant_id=tenant_id)
    )
    code = second_factor.new_code()
    try:
        with db.begin_nested():
            db.add(
                SecondStepTicket(
                    tenant_id=tenant_id,
                    party_id=access.party_id,
                    kind=_MAILED,
                    token_hash=_mailed_hash(access, code),
                    stamp=_stamp(access),
                    expires_at=until,
                )
            )
            db.flush()
            subject = "Your code to set up the second sign-in step"
            create_dispatch(
                db,
                tenant_id,
                idempotency_key=f"portal-enrol-code:{_mailed_hash(access, code)[:32]}",
                on_conflict="return_existing",
                channel="email",
                category="account.access",
                address=access.email,
                subject=subject,
                text=(
                    f"{subject}: {{secret}}\n"
                    "If you are not setting it up, somebody has your password: "
                    f"contact {account_notices.help_contact(db, tenant_id)} at once.\n"
                ),
                secret=code,
                secret_until=until,
                template_provenance="kernel:portal_enrolment_code",
            )
    except Exception as error:  # the same page either way
        logger.error("enrolment code not queued: %s", type(error).__name__)


def _take_mailed(db: Session, access: PortalAccess, code: str) -> bool:
    ticket = db.scalar(
        select(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == access.tenant_id,
            SecondStepTicket.party_id == access.party_id,
            SecondStepTicket.kind == _MAILED,
            SecondStepTicket.token_hash == _mailed_hash(access, code),
            SecondStepTicket.stamp == _stamp(access),
            SecondStepTicket.used_at.is_(None),
            SecondStepTicket.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    return ticket is not None and second_factor.spend(db, ticket)


def confirm(
    db: Session, access: PortalAccess, *, code: str, enrolment_code: str
) -> list[str] | None:
    """Finish with a first authenticator code and the second proof: the
    company's code or the one mailed. Returns the recovery codes, shown once."""
    row = _made(db, access)
    if row.confirmed_at is not None or not _count(db, row):
        return None
    given = bool(
        row.code_hash
        and row.code_expires_at
        and aware(row.code_expires_at) > datetime.now(UTC)
        and row.code_hash == second_factor.code_hash("portal-enrol", enrolment_code)
    )
    step = _totp_step(row, code)
    if step is None or not (given or _take_mailed(db, access, enrolment_code)):
        return None
    codes: set[str] = set()
    while len(codes) < second_factor.RECOVERY_CODE_COUNT:
        codes.add(second_factor.new_code())
    row.recovery_hashes = [
        second_factor.code_hash("portal-recovery", c) for c in sorted(codes)
    ]
    row.confirmed_at, row.last_step = datetime.now(UTC), step
    row.code_hash, row.failed_attempts, row.locked_until = None, 0, None
    db.flush()
    account_notices.tell(db, access.tenant_id, access.party_id, "set_up")
    return sorted(codes)


def reset(db: Session, access: PortalAccess) -> None:
    row = _row(db, access)
    if row is not None:
        confirmed = row.confirmed_at is not None
        row.sealed_value, row.confirmed_at, row.recovery_hashes = None, None, None
        row.code_hash, row.pending_hash = None, None
        row.failed_attempts, row.locked_until = 0, None
        db.flush()
        if confirmed:
            account_notices.tell(db, access.tenant_id, access.party_id, "taken_off")


class _Store:
    """Moves and drops the sealed keys when the app key changes."""

    def rewrite(self, connection: Connection, active_key_id: str) -> int:
        rows = connection.execute(
            select(
                PortalSecondFactor.id,
                PortalSecondFactor.tenant_id,
                PortalSecondFactor.access_id,
                PortalSecondFactor.sealed_value,
            ).where(PortalSecondFactor.sealed_value.is_not(None))
        ).all()
        moved = 0
        for row in rows:
            if settings_crypto.sealed_key_id(row.sealed_value) == active_key_id:
                continue
            value = reseal_person_secret(
                row.sealed_value, **_bound(row.tenant_id, row.access_id)
            )
            connection.execute(
                update(PortalSecondFactor)
                .where(PortalSecondFactor.id == row.id)
                .values(sealed_value=value)
            )
            moved += 1
        return moved

    def discard(self, connection: Connection, key_ids: Sequence[str] | None) -> int:
        dropped = 0
        for row in connection.execute(
            select(PortalSecondFactor.id, PortalSecondFactor.sealed_value).where(
                PortalSecondFactor.sealed_value.is_not(None)
            )
        ).all():
            if (
                key_ids is not None
                and settings_crypto.sealed_key_id(row.sealed_value) not in key_ids
            ):
                continue
            connection.execute(
                update(PortalSecondFactor)
                .where(PortalSecondFactor.id == row.id)
                .values(sealed_value=None, confirmed_at=None)
            )
            dropped += 1
        return dropped


register_sealed_store(_Store())
