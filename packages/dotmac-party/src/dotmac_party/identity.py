"""Identity details of a person or company: a right of their own.

The identity number is sealed and shows as Set or Not set; showing it is
recorded. A check is asked through the integrator, after consent. A provider
that does not answer is "Could not be checked", never "Does not match".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import link_on, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.models import PartyPerson
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_party import openers
from dotmac_party.contracts import PartyChangeRefused, PartyInvariantError
from dotmac_party.models import PartyIdentity
from dotmac_party.settings import IDENTITY_CONSENT_REQUIRED

_NUMBER = "identity_number_secret_sealed"
AUDIT_CHANGE = "party.identity.change"
AUDIT_CONSENT = "party.identity.consent"
#: The link that calls the integrator, and the point it answers at.
CHECK_LINK = "party_identity_check"
CHECKER_POINT = "party.identity_checker"
CHECK_RIGHT = "party.identity.check"
GENDERS = ("female", "male", "non_binary", "other", "not_known")
_UNSET: Any = object()

#: The integrator's answer, as the words shown. Anything else is "not checked".
CHECK_WORDS = {
    "waiting": "Waiting",
    "fits": "Matches",
    "differs": "Does not match",
    "not_found": "Does not match",
    "not_checked": "Could not be checked",
}


class NoIdentityCheck(PartyInvariantError):
    """No integrator to ask, or asking is switched off."""

    def __init__(self) -> None:
        super().__init__("No identity check is set up")


@dataclass(frozen=True, slots=True)
class IdentityView:
    date_of_birth: date | None
    gender: str | None
    tax_number: str | None
    website: str | None
    #: "Set" or "Not set"; the number itself only by the record page's Show.
    identity_number: str


def _row(db: Session, tenant_id: UUID, party_id: UUID) -> PartyIdentity | None:
    return db.scalar(
        sa.select(PartyIdentity).where(
            PartyIdentity.tenant_id == tenant_id,
            PartyIdentity.party_id == party_id,
        )
    )


def _made(db: Session, tenant_id: UUID, party_id: UUID) -> PartyIdentity:
    row = _row(db, tenant_id, party_id)
    if row is None:
        # the id is needed before the first flush: a secret is sealed to its row
        row = PartyIdentity(id=uuid4(), tenant_id=tenant_id, party_id=party_id)
        db.add(row)
    return row


def _audit(
    db: Session, tenant_id: UUID, actor: UUID, action: str, party_id: UUID, details
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor,
        actor_type="user",
        actor_id=str(actor),
        action=action,
        entity_type="party",
        entity_id=str(party_id),
        details=details,
    )


def _require_read(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    can: Callable[[str], bool],
    person: UUID | None,
) -> None:
    if not openers.identity_visible(db, tenant_id, {party_id}, can, person=person):
        raise PartyChangeRefused(("identity",))


def identity_of(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    party_id: UUID,
    person: UUID | None = None,
) -> IdentityView:
    _require_read(db, scope.tenant_id, party_id, can, person)
    row = _row(db, scope.tenant_id, party_id)
    if row is None:
        return IdentityView(None, None, None, None, "Not set")
    return IdentityView(
        row.date_of_birth,
        row.gender,
        row.tax_number,
        row.website,
        "Set" if row.identity_number_secret_sealed else "Not set",
    )


def set_identity(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    date_of_birth: date | None = _UNSET,
    gender: str | None = _UNSET,
    tax_number: str | None = _UNSET,
    website: str | None = _UNSET,
    identity_number: str | None = _UNSET,
    died_on: date | None = _UNSET,
) -> None:
    """A field not named stays. Needs the change right and Identity details."""
    tenant_id = scope.tenant_id
    openers.require_change(db, scope=scope, party_id=party_id, through=through, can=can)
    openers.identity_rights(db, tenant_id, party_id, can)
    row = _made(db, tenant_id, party_id)
    changed = []
    given = {
        "date_of_birth": date_of_birth,
        "gender": gender,
        "tax_number": tax_number,
        "website": website,
        "died_on": died_on,
    }
    if gender is not _UNSET and gender is not None and gender not in GENDERS:
        raise PartyInvariantError("unknown gender")
    for name, value in given.items():
        if value is not _UNSET and getattr(row, name) != value:
            setattr(row, name, value)
            changed.append(name)
    if identity_number is not _UNSET:
        plain = "".join((identity_number or "").split())
        if plain and not (len(plain) == 11 and plain.isdigit()):
            raise PartyInvariantError("an identity number has 11 digits")
        _put_number(row, plain)
        changed.append("identity_number")
    if changed:
        db.flush()
        # the names of what changed only, never a value
        _audit(db, tenant_id, actor, AUDIT_CHANGE, party_id, {"fields": changed})


def _number(row: PartyIdentity) -> str | None:
    return open_secret_of(row, _NUMBER)


def _put_number(row: PartyIdentity, plain: str) -> None:
    """Sealed to this organisation, table, column and row; empty clears."""
    if plain:
        put_secret(row, _NUMBER, plain)
    else:
        setattr(row, _NUMBER, None)
    row.number_changed_at = datetime.now(UTC)


def set_birth_date(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
    born: date,
) -> None:
    """The date of birth alone, for a module that holds its own right to it (its
    staff). The caller asks that right; a running record of another module that
    opens this person still asks its identity right."""
    tenant_id = scope.tenant_id
    if not is_super_administrator(db, tenant_id, actor):
        if openers.identity_barred(db, tenant_id, party_id, can):
            raise PartyChangeRefused(("identity",))
    if born >= company_day(db, scope.tenant_id, datetime.now(UTC)):
        raise PartyInvariantError("a date of birth is in the past")
    openers.locked_party(db, tenant_id, party_id)
    row = _made(db, tenant_id, party_id)
    if row.date_of_birth != born:
        row.date_of_birth = born
        db.flush()
        _audit(
            db, tenant_id, actor, AUDIT_CHANGE, party_id, {"fields": ["date_of_birth"]}
        )


def record_consent(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
    how: str,
    on: datetime | None = None,
) -> None:
    openers.identity_rights(db, scope.tenant_id, party_id, can)
    if not how.strip():
        raise PartyInvariantError("say how the person consented")
    row = _made(db, scope.tenant_id, party_id)
    row.consent_at = on or datetime.now(UTC)
    row.consent_how, row.consent_recorded_by = how.strip(), actor
    db.flush()
    # that it was recorded only: the words are read under the identity rights
    _audit(db, scope.tenant_id, actor, AUDIT_CONSENT, party_id, {})


def ask_identity_check(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
) -> UUID:
    tenant_id = scope.tenant_id
    openers.identity_rights(db, tenant_id, party_id, can)
    if not can(CHECK_RIGHT):
        raise PartyInvariantError("checking a number needs its own right")
    row = _row(db, tenant_id, party_id)
    if row is None or not row.identity_number_secret_sealed:
        raise PartyInvariantError("no identity number is set")
    if (
        resolve(db, IDENTITY_CONSENT_REQUIRED, tenant_id=tenant_id)
        and row.consent_at is None
    ):
        raise PartyInvariantError("record the person's consent first")
    person = db.get(PartyPerson, party_id)
    if person is None:
        raise PartyInvariantError("only a person has an identity check")
    details = {"first_name": person.first_name, "last_name": person.last_name}
    if row.date_of_birth:
        details["date_of_birth"] = row.date_of_birth.isoformat()
    # the switch holds asking back only
    checker = partner(CHECKER_POINT) if link_on(db, tenant_id, CHECK_LINK) else None
    if checker is None:
        raise NoIdentityCheck
    return checker.ask(
        db,
        tenant_id=tenant_id,
        party_id=party_id,
        number=_number(row),
        details={k: v for k, v in details.items() if v},
        asked_by=actor,
        # the integrator keeps with the question when and how they agreed
        consent_on=None
        if row.consent_at is None
        else company_day(db, scope.tenant_id, row.consent_at),
        consent_how=row.consent_how or "",
    )


def check_word(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    party_id: UUID,
    person: UUID | None = None,
) -> tuple[str, datetime | None, str, str]:
    """What the last check of the number now set said, when, for "Does not
    match" the provider's reason, and the provider asked."""
    tenant_id = scope.tenant_id
    _require_read(db, tenant_id, party_id, can, person)
    row = _row(db, tenant_id, party_id)
    checker = partner(CHECKER_POINT)
    if checker is None or row is None or not row.identity_number_secret_sealed:
        return ("Not checked", None, "", "")
    check = checker.check_of(
        db, tenant_id=tenant_id, party_id=party_id, number=_number(row)
    )
    if check is None:
        # asked long ago: the number is no longer recognisable, the result stays
        check = checker.forgotten_check_of(
            db, tenant_id=tenant_id, party_id=party_id, since=row.number_changed_at
        )
    if check is None:
        return ("Not checked", None, "", "")
    word = CHECK_WORDS.get(check.status, "Not checked")
    if word == "Does not match" and check.confirmed_at is not None:
        word = "Accepted by a person"
    reason = (check.code or "") if word == "Does not match" else ""
    return (word, check.answered_at, reason, check.provider or "")


def accept_difference(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
    reason: str,
) -> None:
    """A person has looked at an answer that does not match and takes it as
    right, saying why. Never one's own. The integrator keeps who, when and why."""
    if actor == party_id:
        raise PartyInvariantError("somebody else accepts your own")
    if not reason.strip():
        raise PartyInvariantError("say why you accept it")
    checker = partner(CHECKER_POINT)
    if checker is None:
        raise NoIdentityCheck
    tenant_id = scope.tenant_id
    openers.identity_rights(db, tenant_id, party_id, can)
    if not can(CHECK_RIGHT):
        raise PartyInvariantError("checking a number needs its own right")
    row = _row(db, tenant_id, party_id)
    if row is None or not row.identity_number_secret_sealed:
        raise PartyInvariantError("no identity number is set")
    check = checker.check_of(
        db, tenant_id=tenant_id, party_id=party_id, number=_number(row)
    )
    if check is None:
        raise PartyInvariantError("there is no answer to accept")
    checker.confirm(
        db,
        tenant_id=tenant_id,
        check_id=check.id,
        actor=actor,
        reason=reason.strip()[:500],
    )


def word_for_number(
    db: Session, *, scope: TenantScope, party_id: UUID, number: str
) -> str:
    """What a check already asked said about this very number of this person;
    empty when none was asked. It asks nothing, and the caller has settled who
    may see the number."""
    checker = partner(CHECKER_POINT)
    if checker is None:
        return ""
    check = checker.check_of(
        db, tenant_id=scope.tenant_id, party_id=party_id, number=number
    )
    return "" if check is None else CHECK_WORDS.get(check.status, "Not checked")


def move_identity(
    db: Session, tenant_id: UUID, *, keep_id: UUID, drop_id: UUID
) -> list[str]:
    """For a merge: empty fields are filled; two different values refuse.
    Returns the names of the fields it filled."""
    old = _row(db, tenant_id, drop_id)
    if old is None:
        return []
    filled: list[str] = []
    row = _made(db, tenant_id, keep_id)
    for name in ("date_of_birth", "gender", "tax_number", "website"):
        value, mine = getattr(old, name), getattr(row, name)
        if value and mine and value != mine:
            raise PartyInvariantError(f"they differ in {name}; settle that first")
        if value and not mine:
            filled.append(name)
        setattr(row, name, mine or value)
    if old.identity_number_secret_sealed:
        number = _number(old)
        if row.identity_number_secret_sealed and number != _number(row):
            raise PartyInvariantError("they differ in identity number")
        if not row.identity_number_secret_sealed:
            filled.append("identity_number")
        _put_number(row, number or "")
    db.flush()
    return filled


def tax_number_for_invoice(db: Session, *, tenant_id: UUID, party_id: UUID) -> str:
    """The one detail printed on the party's own invoice; empty when not set.
    For the module that names a customer on an invoice, nothing else."""
    row = _row(db, tenant_id, party_id)
    return "" if row is None else str(row.tax_number or "")


__all__ = [
    "tax_number_for_invoice",
    "AUDIT_CHANGE",
    "AUDIT_CONSENT",
    "CHECK_RIGHT",
    "CHECK_WORDS",
    "GENDERS",
    "CHECKER_POINT",
    "CHECK_LINK",
    "IdentityView",
    "NoIdentityCheck",
    "ask_identity_check",
    "check_word",
    "identity_of",
    "move_identity",
    "record_consent",
    "set_identity",
]
