"""Tenant Party context decisions extracted product-first from Sub.

Every command requires an explicit :class:`~dotmac_kernel.cache.TenantScope`,
mutates inside the caller's transaction, and flushes without commit or rollback.
The module never authenticates a Party, grants a permission, owns an Account,
or infers identity from a contact value.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TypeVar
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyType
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_party.contracts import (
    AddContactPoint,
    AssignPartyRole,
    ContactConsentStatus,
    ContactVerificationStatus,
    PartyConflict,
    PartyInvariantError,
    PartyNotFound,
    RecordExternalReference,
    RoleStatus,
)
from dotmac_party.models import (
    PartyContactPoint,
    PartyExternalReference,
    PartyRole,
)
from dotmac_party.vocabulary import (
    PartyVocabularyError,
    PartyVocabularyRegistry,
)

_Model = TypeVar("_Model")

#: An address somebody only said is theirs: it recognises a sender, and nothing
#: is sent to it, and nothing is opened by it, until it is confirmed.
CLAIMED = ContactVerificationStatus.PENDING.value
#: A press on a link for offers: somebody reads that mailbox. It lifts a claim
#: and is no confirmation: nothing with a code goes there because of it.
BY_OFFERS = "offers_link"


def forget_uncounted_yes(
    point: PartyContactPoint, *, source: str, new_value: bool = False
) -> bool:
    """The one rule for an old yes to offers. Call it BEFORE a way changes.

    A yes that did not count (the way was ended, or only claimed and nobody
    pressed for offers) must not begin to count because somebody brings the way
    into use or confirms it: it becomes "unknown". With ``new_value`` the way
    gets another value, and no yes was said for that one. A "no" always stays,
    and a yes given or repeated by the holder afterwards counts. Whether it
    was taken."""
    if point.consent_status != ContactConsentStatus.OPTED_IN.value:
        return False
    counted = point.is_active and (
        point.verification_status != CLAIMED or point.verification_source == BY_OFFERS
    )
    if counted and not new_value:
        return False
    point.consent_status = ContactConsentStatus.UNKNOWN.value
    point.consent_source = source
    point.consent_captured_at = datetime.now(UTC)
    return True


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-party requires an explicit TenantScope")
    return scope.tenant_id


def _required(value: str | None, field: str) -> str:
    normalized = (value or "").strip()
    if not normalized:
        raise PartyInvariantError(f"{field} must not be empty")
    return normalized


def _window(valid_from: datetime | None, valid_until: datetime | None) -> None:
    if valid_from is not None and valid_until is not None and valid_until <= valid_from:
        raise PartyInvariantError("valid_until must be after valid_from")


def _declared(load: Callable[[], _Model]) -> _Model:
    try:
        return load()
    except PartyVocabularyError as exc:
        raise PartyInvariantError(str(exc)) from exc


def _one(statement: Select[tuple[_Model]], db: Session, detail: str) -> _Model:
    row = db.scalar(statement)
    if row is None:
        raise PartyNotFound(detail)
    return row


def _party(db: Session, tenant_id: UUID, party_id: UUID) -> Party:
    party = _one(
        select(Party).where(Party.tenant_id == tenant_id, Party.id == party_id),
        db,
        f"Party {party_id} was not found in tenant {tenant_id}",
    )
    if not party.is_active:
        raise PartyInvariantError(f"Party {party_id} is inactive")
    return party


def _typed_party(
    db: Session, tenant_id: UUID, party_id: UUID, expected: PartyType
) -> Party:
    party = _party(db, tenant_id, party_id)
    if party.party_type != expected:
        label = "Person" if expected is PartyType.person else "Organization"
        raise PartyInvariantError(f"Party {party_id} must be a {label} Party")
    return party


def _role(db: Session, tenant_id: UUID, role_id: UUID) -> PartyRole:
    return _one(
        select(PartyRole).where(
            PartyRole.tenant_id == tenant_id, PartyRole.id == role_id
        ),
        db,
        f"PartyRole {role_id} was not found in tenant {tenant_id}",
    )


def _contact_point(
    db: Session, tenant_id: UUID, contact_point_id: UUID
) -> PartyContactPoint:
    return _one(
        select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.id == contact_point_id,
        ),
        db,
        f"PartyContactPoint {contact_point_id} was not found in tenant {tenant_id}",
    )


def _flush_new(db: Session, row: _Model, *, detail: str) -> _Model:
    from dotmac_kernel.db import conflict_savepoint

    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise PartyConflict(detail) from exc
    return row


def assign_role(
    db: Session,
    *,
    scope: TenantScope,
    vocabulary: PartyVocabularyRegistry,
    command: AssignPartyRole,
) -> PartyRole:
    tenant_id = _tenant(scope)
    _party(db, tenant_id, command.party_id)
    spec = _declared(lambda: vocabulary.role_type(command.role_type))
    role_key = _required(command.role_key, "role_key").lower()
    if spec.key_required and role_key == "default":
        raise PartyInvariantError(
            f"role_type {spec.code!r} requires an explicit non-default role_key"
        )
    if not spec.key_required and role_key != "default":
        raise PartyInvariantError(
            f"role_type {spec.code!r} requires role_key='default'"
        )
    _window(command.valid_from, command.valid_until)
    existing = db.scalar(
        select(PartyRole.id).where(
            PartyRole.tenant_id == tenant_id,
            PartyRole.party_id == command.party_id,
            PartyRole.role_type == spec.code,
            PartyRole.role_key == role_key,
        )
    )
    if existing is not None:
        raise PartyConflict(
            f"Party {command.party_id} already has role {spec.code}:{role_key}"
        )
    return _flush_new(
        db,
        PartyRole(
            tenant_id=tenant_id,
            party_id=command.party_id,
            role_type=spec.code,
            role_key=role_key,
            status=command.status.value,
            valid_from=command.valid_from,
            valid_until=command.valid_until,
            source=(command.source or "").strip() or None,
            metadata_=dict(command.metadata) or None,
        ),
        detail=f"Party role {spec.code}:{role_key} conflicts",
    )


_ROLE_TRANSITIONS: dict[RoleStatus, frozenset[RoleStatus]] = {
    RoleStatus.PENDING: frozenset({RoleStatus.ACTIVE, RoleStatus.ENDED}),
    RoleStatus.ACTIVE: frozenset({RoleStatus.SUSPENDED, RoleStatus.ENDED}),
    RoleStatus.SUSPENDED: frozenset({RoleStatus.ACTIVE, RoleStatus.ENDED}),
    RoleStatus.ENDED: frozenset(),
}


def transition_role(
    db: Session,
    *,
    scope: TenantScope,
    role_id: UUID,
    status: RoleStatus,
) -> PartyRole:
    tenant_id = _tenant(scope)
    role = _role(db, tenant_id, role_id)
    current = RoleStatus(role.status)
    if current is status:
        return role
    if status not in _ROLE_TRANSITIONS[current]:
        terminal = " terminal" if current is RoleStatus.ENDED else ""
        raise PartyInvariantError(
            f"PartyRole {role_id} is in{terminal} status {current.value!r}; "
            f"transition to {status.value!r} is not allowed"
        )
    role.status = status.value
    db.flush()
    return role


def add_contact_point(
    db: Session,
    *,
    scope: TenantScope,
    vocabulary: PartyVocabularyRegistry,
    command: AddContactPoint,
) -> PartyContactPoint:
    from dotmac_kernel.db import conflict_savepoint

    tenant_id = _tenant(scope)
    _party(db, tenant_id, command.party_id)
    spec = _declared(lambda: vocabulary.contact_channel(command.channel_type))
    try:
        normalized_value = spec.normalizer(command.value)
    except (PartyVocabularyError, ValueError) as exc:
        raise PartyInvariantError(str(exc)) from exc
    normalized_value = _required(normalized_value, "contact value")
    scope_key = _required(command.scope_key, "scope_key").lower()
    provider_values = (
        (command.provider or "").strip(),
        (command.provider_account_id or "").strip(),
        (command.external_subject_id or "").strip(),
    )
    if any(provider_values) and not all(provider_values):
        raise PartyInvariantError(
            "provider, provider_account_id, and external_subject_id must be "
            "supplied together"
        )
    if spec.requires_provider_identity and not all(provider_values):
        raise PartyInvariantError(
            f"contact channel {spec.code!r} requires provider, provider account, "
            "and immutable provider subject identity"
        )
    if db.scalar(
        select(PartyContactPoint.id).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == command.party_id,
            PartyContactPoint.channel_type == spec.code,
            PartyContactPoint.normalized_value == normalized_value,
            PartyContactPoint.scope_key == scope_key,
        )
    ):
        raise PartyConflict("the exact Party contact point already exists")

    current_primary: PartyContactPoint | None = None
    if command.is_primary:
        current_primary = db.scalar(
            select(PartyContactPoint)
            .where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.party_id == command.party_id,
                PartyContactPoint.channel_type == spec.code,
                PartyContactPoint.scope_key == scope_key,
                PartyContactPoint.is_primary.is_(True),
                PartyContactPoint.is_active.is_(True),
            )
            .with_for_update()
        )

    point = PartyContactPoint(
        tenant_id=tenant_id,
        party_id=command.party_id,
        channel_type=spec.code,
        normalized_value=normalized_value,
        display_value=(command.display_value or "").strip() or command.value.strip(),
        scope_key=scope_key,
        provider=provider_values[0] or None,
        provider_account_id=provider_values[1] or None,
        external_subject_id=provider_values[2] or None,
        is_primary=command.is_primary,
        source=(command.source or "").strip() or None,
        metadata_=dict(command.metadata) or None,
    )
    try:
        with conflict_savepoint(db):
            if current_primary is not None:
                current_primary.is_primary = False
                db.flush()
            db.add(point)
            db.flush()
    except IntegrityError as exc:
        raise PartyConflict("Party contact point conflicts") from exc
    return point


def set_contact_active(
    db: Session,
    *,
    scope: TenantScope,
    contact_point_id: UUID,
    active: bool,
) -> PartyContactPoint:
    point = _contact_point(db, _tenant(scope), contact_point_id)
    if point.is_active is active:
        return point
    if active:
        forget_uncounted_yes(point, source="brought into use")
    point.is_active = active
    if not active:
        point.is_primary = False
    db.flush()
    return point


def set_primary_contact(
    db: Session,
    *,
    scope: TenantScope,
    contact_point_id: UUID,
) -> PartyContactPoint:
    from dotmac_kernel.db import conflict_savepoint

    tenant_id = _tenant(scope)
    point = _contact_point(db, tenant_id, contact_point_id)
    if not point.is_active:
        raise PartyInvariantError("an inactive contact point cannot be primary")
    if point.verification_status == ContactVerificationStatus.PENDING.value:
        raise PartyInvariantError("confirm it before it becomes the main one")
    current = db.scalar(
        select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == point.party_id,
            PartyContactPoint.channel_type == point.channel_type,
            PartyContactPoint.scope_key == point.scope_key,
            PartyContactPoint.is_primary.is_(True),
            PartyContactPoint.is_active.is_(True),
        )
        .with_for_update()
    )
    if current is not None and current.id == point.id:
        return point
    try:
        with conflict_savepoint(db):
            if current is not None:
                current.is_primary = False
                db.flush()
            point.is_primary = True
            db.flush()
    except IntegrityError as exc:
        raise PartyConflict("Party primary contact conflicts") from exc
    return point


def set_contact_verification(
    db: Session,
    *,
    scope: TenantScope,
    contact_point_id: UUID,
    status: ContactVerificationStatus,
    source: str,
    occurred_at: datetime,
) -> PartyContactPoint:
    point = _contact_point(db, _tenant(scope), contact_point_id)
    forget_uncounted_yes(point, source="confirmed")
    point.verification_status = status.value
    point.verification_source = _required(source, "verification source")
    point.verified_at = (
        occurred_at if status is ContactVerificationStatus.VERIFIED else None
    )
    db.flush()
    return point


def set_contact_consent(
    db: Session,
    *,
    scope: TenantScope,
    contact_point_id: UUID,
    status: ContactConsentStatus,
    source: str,
    occurred_at: datetime,
) -> PartyContactPoint:
    point = _contact_point(db, _tenant(scope), contact_point_id)
    point.consent_status = status.value
    point.consent_source = _required(source, "consent source")
    point.consent_captured_at = occurred_at
    db.flush()
    return point


def record_external_reference(
    db: Session,
    *,
    scope: TenantScope,
    command: RecordExternalReference,
) -> PartyExternalReference:
    tenant_id = _tenant(scope)
    _party(db, tenant_id, command.party_id)
    source_system = _required(command.source_system, "source_system").lower()
    entity_type = _required(command.entity_type, "entity_type").lower()
    external_id = _required(command.external_id, "external_id")
    source = _required(command.source, "source")
    if db.scalar(
        select(PartyExternalReference.id).where(
            PartyExternalReference.tenant_id == tenant_id,
            PartyExternalReference.source_system == source_system,
            PartyExternalReference.entity_type == entity_type,
            PartyExternalReference.external_id == external_id,
        )
    ):
        raise PartyConflict(
            "external reference already resolves to a Party in this tenant"
        )
    return _flush_new(
        db,
        PartyExternalReference(
            tenant_id=tenant_id,
            party_id=command.party_id,
            source_system=source_system,
            entity_type=entity_type,
            external_id=external_id,
            source=source,
            metadata_=dict(command.metadata) or None,
        ),
        detail="Party external reference conflicts",
    )


__all__ = [
    "add_contact_point",
    "assign_role",
    "record_external_reference",
    "set_contact_active",
    "set_contact_consent",
    "set_primary_contact",
    "set_contact_verification",
    "transition_role",
]
