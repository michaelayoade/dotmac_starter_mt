"""The second sign-in step: authenticator codes, recovery codes, the pending
sign-in, enrolment codes, remembered devices, and who must use it.

Nothing here commits, and the caller's transaction MUST commit after a refusal,
or the count of wrong codes is lost.

Rules that hold here:

- a password alone never makes a session for a person who must use the step;
- enrolment needs a second proof (an enrolment code), or a recovery code;
- the key of an unfinished enrolment belongs to one pending sign-in, so nobody
  else who has the password reads it;
- each try is counted under the person's row lock before it is checked;
- each authenticator code and each single-use value works once;
- a password change ends pending sign-ins and remembered devices.

The step applies where the sign-in module that can carry it out is composed: its
sign-in route carries `STEP_PAGES_ATTR` (see `composed`).
"""

from __future__ import annotations

import base64
import hmac
import logging
import secrets
import string
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Connection, delete, select, update
from sqlalchemy.orm import Session

from dotmac_kernel import account_notices, address_confirmation, settings_crypto
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.models import (
    OneTimeLink,
    Party,
    PartyRoleGrant,
    Role,
    SecondFactor,
    SecondFactorRecoveryCode,
    SecondStepDevice,
    SecondStepRoleRule,
    SecondStepTicket,
    UserCredential,
)
from dotmac_kernel.person_sealed import (
    PersonSecretError,
    open_person_secret,
    reseal_person_secret,
    seal_person_secret,
)
from dotmac_kernel.role_rights import sensitive_roles
from dotmac_kernel.security import hash_token
from dotmac_kernel.sessions import aware
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

logger = logging.getLogger(__name__)

PURPOSE: Final = "second_factor.totp"
_PLANE: Final = "tenant"
RECOVERY_CODE_COUNT: Final = 10
STEP_PAGES_ATTR: Final = "__dotmac_second_step_pages__"
_STATE: Final = "second_step_composed"
_STEP_SECONDS: Final = 30
_ALPHABET: Final = "23456789" + "".join(
    c for c in string.ascii_uppercase if c not in "OI"
)


def _number(
    key: str, default: int, least: int, most: int, label: str
) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain.auth,
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        min_value=least,
        max_value=most,
        label=label,
        description=label,
    )


ATTEMPTS = _number("second_step_attempts", 5, 3, 10, "Wrong codes before a lock")
LOCK_MINUTES = _number(
    "second_step_lock_minutes", 15, 15, 1440, "Lock after wrong codes (minutes)"
)
DEVICE_DAYS = _number(
    "second_step_remember_days", 30, 0, 90, "Remember a device (days, 0 off)"
)
CODE_MINUTES = _number(
    "second_step_code_minutes", 10, 1, 10, "One-time code lasts (minutes)"
)
register_specs([ATTEMPTS, LOCK_MINUTES, DEVICE_DAYS, CODE_MINUTES])


class Ticket(StrEnum):
    CODE = "code"  # password right, waiting for an authenticator code
    ENROL = "enrol"  # password right, waiting to enrol
    REENROL = "reenrol"  # a recovery code used: enrol at once, proof given
    ENROLMENT_CODE = "enrolment_code"  # proof from somebody or the server
    MAILED_CODE = "enrol_mail"  # the same proof, sent to the sign-in address


@dataclass(frozen=True, slots=True)
class Check:
    #: "totp", "recovery", "refused", "locked" or "unopenable".
    result: str
    wait: int = 0

    @property
    def ok(self) -> bool:
        return self.result in ("totp", "recovery")


def composed(connection: Any) -> bool:
    """Does this application serve the second step's sign-in? Looked up once."""
    app = connection.scope.get("app")
    if app is None:
        return False
    found = getattr(app.state, _STATE, None)
    if found is None:
        found = any(
            getattr(getattr(route, "endpoint", None), STEP_PAGES_ATTR, False)
            for route in iter_effective_routes(app.routes)
        )
        setattr(app.state, _STATE, found)
    return bool(found)


# ── Who must ────────────────────────────────────────────────────────────────


def required(db: Session, *, tenant_id: UUID, party_id: UUID) -> bool:
    """Does any role this person holds need the step? A role's own rule wins;
    without one, a role that reaches a sensitive permission needs it."""
    held = db.scalars(
        select(Role.slug)
        .join(
            PartyRoleGrant,
            (PartyRoleGrant.tenant_id == Role.tenant_id)
            & (PartyRoleGrant.role_id == Role.id),
        )
        .where(Role.tenant_id == tenant_id, PartyRoleGrant.party_id == party_id)
    ).all()
    if not held:
        return False
    rules = {
        row.role_slug: row.rule
        for row in db.scalars(
            select(SecondStepRoleRule).where(SecondStepRoleRule.tenant_id == tenant_id)
        )
    }
    by_default = sensitive_roles(db, tenant_id)
    return any(
        rules.get(slug) == "required" or (slug not in rules and slug in by_default)
        for slug in held
    )


def role_rules(db: Session, tenant_id: UUID) -> dict[str, str]:
    return {
        row.role_slug: row.rule
        for row in db.scalars(
            select(SecondStepRoleRule).where(SecondStepRoleRule.tenant_id == tenant_id)
        )
    }


def set_role_rule(
    db: Session, *, tenant_id: UUID, role_slug: str, rule: str | None
) -> None:
    """`required`, `off`, or None for the default. The caller audits and guards."""
    db.execute(
        delete(SecondStepRoleRule).where(
            SecondStepRoleRule.tenant_id == tenant_id,
            SecondStepRoleRule.role_slug == role_slug,
        )
    )
    if rule is not None:
        db.add(SecondStepRoleRule(tenant_id=tenant_id, role_slug=role_slug, rule=rule))
    db.flush()


# ── The person ──────────────────────────────────────────────────────────────


def _stamp(db: Session, tenant_id: UUID, party_id: UUID) -> str:
    """Changes with the password."""
    stored = db.scalar(
        select(UserCredential.password_hash).where(
            UserCredential.tenant_id == tenant_id,
            UserCredential.party_id == party_id,
        )
    )
    return hash_token(f"2s-stamp:{stored or ''}")


def _bound(tenant_id: UUID, party_id: UUID) -> dict[str, Any]:
    return {
        "purpose": PURPOSE,
        "plane": _PLANE,
        "subject_id": party_id,
        "organisation_id": tenant_id,
    }


def _factor(
    db: Session, tenant_id: UUID, party_id: UUID, *, lock: bool = False
) -> SecondFactor | None:
    query = select(SecondFactor).where(
        SecondFactor.tenant_id == tenant_id, SecondFactor.party_id == party_id
    )
    if lock:
        query = query.with_for_update()
    return db.scalars(query.execution_options(populate_existing=True)).first()


def enrolled(db: Session, *, tenant_id: UUID, party_id: UUID) -> bool:
    row = _factor(db, tenant_id, party_id)
    return row is not None and row.confirmed_at is not None


def _counting_row(db: Session, tenant_id: UUID, party_id: UUID) -> SecondFactor:
    """The person's row, locked; made if absent so there is a count to keep."""
    row = _factor(db, tenant_id, party_id, lock=True)
    if row is None:
        row = SecondFactor(
            tenant_id=tenant_id,
            party_id=party_id,
            stamp=_stamp(db, tenant_id, party_id),
            failed_attempts=0,
        )
        db.add(row)
        db.flush()
    return row


def _count(db: Session, row: SecondFactor) -> Check | None:
    """Count one try BEFORE it is checked. A password change clears the count."""
    now = datetime.now(UTC)
    stamp = _stamp(db, row.tenant_id, row.party_id)
    if row.stamp != stamp:
        row.stamp, row.failed_attempts, row.locked_until = stamp, 0, None
    if row.locked_until is not None and aware(row.locked_until) > now:
        left = (aware(row.locked_until) - now).total_seconds()
        return Check("locked", max(int(left), 1))
    tries = (row.failed_attempts or 0) + 1
    if tries >= resolve(db, ATTEMPTS, tenant_id=row.tenant_id):
        # This try is still checked; the next one waits.
        minutes = resolve(db, LOCK_MINUTES, tenant_id=row.tenant_id)
        row.locked_until = now + timedelta(minutes=minutes)
        tries = 0
    row.failed_attempts = tries
    db.flush()
    return None


def _clear(db: Session, row: SecondFactor) -> None:
    row.failed_attempts, row.locked_until = 0, None
    db.flush()


# ── Codes ───────────────────────────────────────────────────────────────────


def totp_code(secret: str, step: int) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.twofactor.hotp import HOTP

    key = base64.b32decode(secret)
    return HOTP(key, 6, hashes.SHA1()).generate(step).decode()  # noqa: S303


def current_step(now: datetime) -> int:
    return int(now.timestamp()) // _STEP_SECONDS


def matching_step(secret: str, code: str) -> int | None:
    """This step or one either side, or None."""
    typed = code.strip().replace(" ", "")
    if not (typed.isascii() and typed.isdigit()):
        return None
    here = current_step(datetime.now(UTC))
    for step in (here - 1, here, here + 1):
        if hmac.compare_digest(typed, totp_code(secret, step)):
            return step
    return None


def _normalise(code: str) -> str:
    return "".join(c for c in code.strip().upper() if c.isalnum())


def code_hash(kind: str, code: str) -> str:
    return hash_token(f"{kind}:{_normalise(code)}")


def new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def check(
    db: Session, *, tenant_id: UUID, party_id: UUID, code: str, recovery: bool = True
) -> Check:
    """An authenticator code, or one unused recovery code. `recovery=False`
    where a recovery code cannot be acted on, so one is not used up for nothing."""
    row = _factor(db, tenant_id, party_id, lock=True)
    if row is None or row.confirmed_at is None or row.sealed_value is None:
        return Check("refused")
    locked = _count(db, row)
    if locked:
        return locked
    try:
        secret = open_person_secret(row.sealed_value, **_bound(tenant_id, party_id))
    except PersonSecretError:
        # A key that cannot be opened lets nobody in, and is never read as
        # "not enrolled". A reset is the way back.
        return Check("unopenable")
    step = matching_step(secret, code)
    if step is not None and (row.last_step is None or row.last_step < step):
        # Under the row lock taken above, so of two equal codes one works.
        row.last_step = step
        _clear(db, row)
        return Check("totp")
    if recovery and len(_normalise(code)) == 10:
        spent = db.execute(
            update(SecondFactorRecoveryCode)
            .where(
                SecondFactorRecoveryCode.tenant_id == tenant_id,
                SecondFactorRecoveryCode.factor_id == row.id,
                SecondFactorRecoveryCode.code_hash == code_hash("mfa-recovery", code),
                SecondFactorRecoveryCode.used_at.is_(None),
            )
            .values(used_at=datetime.now(UTC))
            .returning(SecondFactorRecoveryCode.id)
            .execution_options(synchronize_session=False)
        ).first()
        if spent is not None:
            _clear(db, row)
            return Check("recovery")
    return Check("refused")


# ── Single-use values ───────────────────────────────────────────────────────


def _ticket_hash(value: str, kind: Ticket) -> str:
    if kind in (Ticket.ENROLMENT_CODE, Ticket.MAILED_CODE):
        return code_hash("2s-enrol", value)
    return hash_token(f"2s-pending:{value}")


def issue_ticket(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    kind: Ticket,
    binding_id: UUID | None = None,
) -> str:
    """A random value, stored only as a hash, bound to the person, the password
    and the kind. A new enrolment code replaces the earlier one; several pending
    sign-ins may exist, so one cannot push another out."""
    now = datetime.now(UTC)
    stale = SecondStepTicket.expires_at <= now
    if kind is Ticket.ENROLMENT_CODE:
        stale = stale | (SecondStepTicket.kind == kind.value)
    db.execute(
        delete(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == party_id,
            stale,
        )
        .execution_options(synchronize_session=False)
    )
    typed = kind in (Ticket.ENROLMENT_CODE, Ticket.MAILED_CODE)
    value = new_code() if typed else secrets.token_urlsafe(32)
    minutes = resolve(db, CODE_MINUTES, tenant_id=tenant_id)
    db.add(
        SecondStepTicket(
            tenant_id=tenant_id,
            party_id=party_id,
            kind=kind.value,
            token_hash=_ticket_hash(value, kind),
            stamp=_stamp(db, tenant_id, party_id),
            expires_at=now + timedelta(minutes=minutes),
            binding_id=binding_id,
        )
    )
    db.flush()
    return value


def ticket(
    db: Session, *, tenant_id: UUID, value: str, kinds: Sequence[Ticket]
) -> SecondStepTicket | None:
    """The unused, unexpired ticket behind `value`, made under the person's
    present password."""
    if not value:
        return None
    for kind in kinds:
        row = db.scalars(
            select(SecondStepTicket)
            .where(
                SecondStepTicket.tenant_id == tenant_id,
                SecondStepTicket.token_hash == _ticket_hash(value, kind),
                SecondStepTicket.kind == kind.value,
                SecondStepTicket.used_at.is_(None),
                SecondStepTicket.expires_at > datetime.now(UTC),
            )
            .execution_options(populate_existing=True)
        ).first()
        if row is not None and row.stamp == _stamp(db, tenant_id, row.party_id):
            return row
    return None


def spend(db: Session, row: SecondStepTicket) -> bool:
    """One conditional update, so a value works once."""
    spent = db.execute(
        update(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == row.tenant_id,
            SecondStepTicket.id == row.id,
            SecondStepTicket.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC), sealed_value=None)
        .returning(SecondStepTicket.id)
        .execution_options(synchronize_session=False)
    ).first()
    return spent is not None


def _address_proved(db: Session, tenant_id: UUID, party_id: UUID, email: str) -> bool:
    """They used a link sent to them after the sign-in address last changed, or
    confirmed this very address by a code themselves."""
    query = select(OneTimeLink.id).where(
        OneTimeLink.tenant_id == tenant_id,
        OneTimeLink.party_id == party_id,
        OneTimeLink.used_at.is_not(None),
    )
    changed = account_notices.sign_in_changed_at(db, tenant_id, party_id)
    if changed is not None:
        query = query.where(OneTimeLink.used_at > changed)
    if db.scalar(query.limit(1)) is not None:
        return True
    return any(
        address.casefold() == email.casefold()
        for _, address in address_confirmation.held(db, tenant_id, party_id)
    )


def mail_code(db: Session, *, tenant_id: UUID, party_id: UUID) -> None:
    """For an enrolment that waits: the second proof, to the address the person
    signs in with and to no other (an address added under My devices can be
    added with the password alone). Nothing is sent where no mail connection is
    on, the address was never proved or changed lately; the administrator's code
    is then the way. One code at a time. The caller says nothing either way."""
    email = db.scalar(
        select(Party.email).where(Party.tenant_id == tenant_id, Party.id == party_id)
    )
    if (
        not email
        or not account_notices.mail_on(db, tenant_id)
        or account_notices.changed_lately(db, tenant_id, party_id)
        or not _address_proved(db, tenant_id, party_id, email)
    ):
        return
    now = datetime.now(UTC)
    waiting = db.scalar(
        select(SecondStepTicket.id)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == party_id,
            SecondStepTicket.kind == Ticket.MAILED_CODE.value,
            SecondStepTicket.stamp == _stamp(db, tenant_id, party_id),
            SecondStepTicket.used_at.is_(None),
            SecondStepTicket.expires_at > now,
        )
        .limit(1)
    )
    if waiting is not None:
        return
    until = now + timedelta(minutes=resolve(db, CODE_MINUTES, tenant_id=tenant_id))
    try:
        with db.begin_nested():
            code = issue_ticket(
                db, tenant_id=tenant_id, party_id=party_id, kind=Ticket.MAILED_CODE
            )
            subject = "Your code to set up the second sign-in step"
            create_dispatch(
                db,
                tenant_id,
                idempotency_key=f"enrol-code:{hash_token(code)[:32]}",
                on_conflict="return_existing",
                channel="email",
                category="account.access",
                address=email,
                subject=subject,
                text=(
                    f"{subject}: {{secret}}\n"
                    "If you are not setting it up, somebody has your password: "
                    f"contact {account_notices.help_contact(db, tenant_id)} at once.\n"
                ),
                secret=code,
                secret_until=until,
                template_provenance="kernel:enrolment_code",
            )
    except Exception as error:  # the same page either way
        logger.error("enrolment code not queued: %s", type(error).__name__)


# ── Enrolment ───────────────────────────────────────────────────────────────


def enrolment_secret(db: Session, row: SecondStepTicket) -> str:
    """The key this pending enrolment shows: its own, made on first sight."""
    db.refresh(row, with_for_update=True)
    if row.sealed_value is not None:
        return open_person_secret(
            row.sealed_value, **_bound(row.tenant_id, row.party_id)
        )
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    row.sealed_value = seal_person_secret(secret, **_bound(row.tenant_id, row.party_id))
    db.flush()
    return secret


def confirm_enrolment(
    db: Session, row: SecondStepTicket, *, code: str, enrolment_code: str = ""
) -> list[str] | Check:
    """Finish with a first authenticator code, and for `ENROL` the enrolment
    code. Returns the recovery codes, shown once."""
    tenant_id, party_id = row.tenant_id, row.party_id
    factor = _counting_row(db, tenant_id, party_id)
    # A recovery code leaves the old factor until the new one is confirmed, so
    # giving up half way locks nobody out.
    replacing = row.kind == Ticket.REENROL.value
    if (factor.confirmed_at is not None and not replacing) or row.sealed_value is None:
        return Check("refused")
    locked = _count(db, factor)
    if locked:
        return locked
    proof = None
    if row.kind == Ticket.ENROL.value:
        proof = ticket(
            db,
            tenant_id=tenant_id,
            value=enrolment_code,
            kinds=(Ticket.ENROLMENT_CODE, Ticket.MAILED_CODE),
        )
        if proof is None or proof.party_id != party_id:
            return Check("refused")
    elif row.kind != Ticket.REENROL.value:
        return Check("refused")
    try:
        secret = open_person_secret(row.sealed_value, **_bound(tenant_id, party_id))
    except PersonSecretError:
        return Check("unopenable")
    step = matching_step(secret, code)
    if step is None or not spend(db, row):
        return Check("refused")
    if proof is not None and not spend(db, proof):
        return Check("refused")
    factor.sealed_value = seal_person_secret(secret, **_bound(tenant_id, party_id))
    factor.confirmed_at = datetime.now(UTC)
    factor.last_step = step
    _clear(db, factor)
    db.execute(
        delete(SecondFactorRecoveryCode)
        .where(
            SecondFactorRecoveryCode.tenant_id == tenant_id,
            SecondFactorRecoveryCode.factor_id == factor.id,
        )
        .execution_options(synchronize_session=False)
    )
    codes: set[str] = set()
    while len(codes) < RECOVERY_CODE_COUNT:
        codes.add(new_code())
    for shown in codes:
        db.add(
            SecondFactorRecoveryCode(
                tenant_id=tenant_id,
                factor_id=factor.id,
                code_hash=code_hash("mfa-recovery", shown),
            )
        )
    db.flush()
    account_notices.tell(db, tenant_id, party_id, "replaced" if replacing else "set_up")
    return sorted(codes)


# ── Remembered devices ──────────────────────────────────────────────────────


def remember_device(db: Session, *, tenant_id: UUID, party_id: UUID) -> str | None:
    """The value for this device's cookie, or None when devices are off."""
    days = resolve(db, DEVICE_DAYS, tenant_id=tenant_id)
    if days <= 0:
        return None
    value = secrets.token_urlsafe(32)
    db.add(
        SecondStepDevice(
            tenant_id=tenant_id,
            party_id=party_id,
            token_hash=hash_token(f"2s-device:{value}"),
            stamp=_stamp(db, tenant_id, party_id),
            expires_at=datetime.now(UTC) + timedelta(days=days),
        )
    )
    db.flush()
    return value


def device_remembered(
    db: Session, *, tenant_id: UUID, party_id: UUID, value: str | None
) -> bool:
    if not value or resolve(db, DEVICE_DAYS, tenant_id=tenant_id) <= 0:
        return False
    stamp = db.scalar(
        select(SecondStepDevice.stamp).where(
            SecondStepDevice.tenant_id == tenant_id,
            SecondStepDevice.party_id == party_id,
            SecondStepDevice.token_hash == hash_token(f"2s-device:{value}"),
            SecondStepDevice.ended_at.is_(None),
            SecondStepDevice.expires_at > datetime.now(UTC),
        )
    )
    return stamp is not None and stamp == _stamp(db, tenant_id, party_id)


def end_devices(db: Session, *, tenant_id: UUID, party_id: UUID) -> None:
    db.execute(
        update(SecondStepDevice)
        .where(
            SecondStepDevice.tenant_id == tenant_id,
            SecondStepDevice.party_id == party_id,
            SecondStepDevice.ended_at.is_(None),
        )
        .values(ended_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def reset(db: Session, *, tenant_id: UUID, party_id: UUID) -> None:
    """A lost phone: the authenticator, its recovery codes, pending values and
    devices. Ending sessions, auditing and deciding who may are the caller's."""
    end_devices(db, tenant_id=tenant_id, party_id=party_id)
    db.execute(
        delete(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == party_id,
            SecondStepTicket.kind != account_notices.OLD_ADDRESS,
        )
        .execution_options(synchronize_session=False)
    )
    row = _factor(db, tenant_id, party_id, lock=True)
    if row is None:
        return
    confirmed = row.confirmed_at is not None
    db.execute(
        delete(SecondFactorRecoveryCode)
        .where(
            SecondFactorRecoveryCode.tenant_id == tenant_id,
            SecondFactorRecoveryCode.factor_id == row.id,
        )
        .execution_options(synchronize_session=False)
    )
    db.delete(row)
    db.flush()
    if confirmed:
        account_notices.tell(db, tenant_id, party_id, "taken_off")


# ── Key rotation ────────────────────────────────────────────────────────────


class _Store:
    """Moves and drops the sealed keys when the app key changes."""

    _MODELS = (SecondFactor, SecondStepTicket)

    def rewrite(self, connection: Connection, active_key_id: str) -> int:
        moved = 0
        for model in self._MODELS:
            rows = connection.execute(
                select(
                    model.id, model.tenant_id, model.party_id, model.sealed_value
                ).where(model.sealed_value.is_not(None))
            ).all()
            for row in rows:
                if settings_crypto.sealed_key_id(row.sealed_value) == active_key_id:
                    continue
                value = reseal_person_secret(
                    row.sealed_value, **_bound(row.tenant_id, row.party_id)
                )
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


__all__ = [
    "ATTEMPTS",
    "CODE_MINUTES",
    "DEVICE_DAYS",
    "LOCK_MINUTES",
    "PURPOSE",
    "RECOVERY_CODE_COUNT",
    "STEP_PAGES_ATTR",
    "Check",
    "PersonSecretError",
    "Ticket",
    "check",
    "code_hash",
    "composed",
    "confirm_enrolment",
    "current_step",
    "device_remembered",
    "end_devices",
    "enrolled",
    "enrolment_secret",
    "issue_ticket",
    "matching_step",
    "new_code",
    "remember_device",
    "required",
    "reset",
    "role_rules",
    "set_role_rule",
    "spend",
    "ticket",
    "totp_code",
]
