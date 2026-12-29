"""Brand profile data, per-field precedence, and resolution that reports itself.

Extracted product-first from `dotmac_sub`'s `BrandProfile` (897 LOC across seven
modules, in production) under ADR-0057 § 2.

## Every resolved field reports its source

ADR-0006 § 3's first safety rule, and the reason `ResolvedBrand` carries a
`sources` map rather than just values. An operator looking at a portal that says
the wrong company name needs to know WHICH layer said it — and a resolver that
returns only the merged result makes that a debugging session instead of a
lookup.

Sub's implementation carries `source_scope`/`source_scope_id` for the whole
record. This generalises it PER FIELD, because per-field precedence is what
ADR-0006 § 3 actually specifies and a whole-record source cannot express "the
name came from the reseller and the legal identity from the platform".

## A lock beats precedence

ADR-0006 § 3's second safety rule. A higher-precedence layer may pin a field, and
a pinned field is not overridable by anything below it. Without locks, precedence
is only a default and a reseller can rebrand the operator's legal identity;
`IDENTITY_FIELDS` exists so a caller can pin exactly that set in one call.

## The three-way boundary (Michael, 2026-08-19)

`dotmac-ui` owns the token vocabulary, the projection logic and contrast
validation. **This module owns the scoped values, their provenance, the
precedence between them and the locks over them** — constrained runtime
brand/accent values are permitted and intended here. **The assembly** maps those
values into `dotmac_ui.BrandOverride`.

So there is deliberately no `brand_override()` in this module: returning a
ready-made override would take the assembly's job back. What the module does
supply is `BRAND_OVERRIDE_INPUTS` — the allowlist, checked against
`BrandOverride`'s own fields — so the assembly's one-line mapping cannot drift.

Colour VALIDATION is still `dotmac-ui`'s, called on write through
`validate_brand_values`. This module owns no colour parser; a second one would
eventually accept something the first refuses.

Importing `dotmac_ui` is the ONE cross-package import this module makes, and it
is the permitted direction: `assembly → module → dotmac-ui → dotmac-kernel`
(ADR-0006 U1). It is not a sibling module.

## Transaction authority (hard rule 8)

Receives a `Session`; only `add` and `flush`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal
from uuid import UUID

from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    held_by,
)
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import execute_once, execute_once_platform
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_brand_profiles.brand_values import validate_brand_values
from dotmac_brand_profiles.models import (
    LEGAL_FIELDS,
    LOCKABLE_FIELDS,
    RETIRED_TENANT_FIELDS,
    VERSION_VALUE_COLUMNS,
    BrandProfile,
    BrandProfileVersion,
    PlatformBrandHostBinding,
    PlatformBrandProfile,
    ProfileStatus,
)
from dotmac_brand_profiles.ports import (
    BrandProfileError,
    HostBindingRefusedError,
    LegalValues,
    LockedFieldError,
    ProfileFields,
    ProfileRefusedError,
    StaleVersionError,
    UnknownLockedFieldError,
)

#: Fields a tenant-plane save may clear (return to the broader level). The name
#: and the legal pair are never cleared: a brand always has a name, and a legal
#: identity is whole or absent.
TENANT_CLEARABLE_FIELDS: frozenset[str] = frozenset(
    {
        "tagline",
        "product_name",
        "primary_hex",
        "accent_hex",
        "logo_file_ref",
        "dark_logo_file_ref",
        "icon_file_ref",
        "support_email",
        "support_phone",
        "support_url",
        "tax_number",
        "sender_email",
        "sender_name",
    }
)

#: ONE audit action, and only on the platform plane.
#:
#: The tenant plane deliberately writes none. `dotmac_kernel.audit
#: .write_audit_event` is a FROZEN facility (`tests/architecture/
#: kernel_facilities.py`): it touches storage, has no prerequisite spec to
#: declare, and its caller set is ratcheted so the debt cannot grow unnoticed.
#: A new caller is refused, and refusing it is correct rather than merely
#: enforced — a module that receives a `Session` does not know WHO acted, and
#: the tenant trail's actor derivation belongs to the adapter that does.
#:
#: So a tenant-plane brand change is audited by the assembly route that made it,
#: exactly as every other tenant-plane change is. The module contributes
#: `record_version`, which is what makes such an audit reconstructable.
#:
#: The platform peer is different in a way that matters: it is MAPPED, with
#: `platform_audit_log.v1` as its declared prerequisite, and its actor is a
#: `PlatformAdmin` the caller already holds.
AUDIT_ACTION_PLATFORM: str = "platform_brand_profile.changed"

SCOPE_UPSERT_TENANT = "brand_profile.upsert"
SCOPE_UPSERT_PLATFORM = "platform_brand_profile.upsert"
SCOPE_BIND_HOST = "platform_brand_profile.bind_host"

_ENTITY_PLATFORM = "platform_brand_profile"


# ── Resolution result ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ResolvedBrand:
    """The merged brand, plus where every field came from.

    `sources` maps each resolved field name to the `scope_type` that supplied
    it, and `locked` names the fields that were pinned. Both are part of the
    contract, not diagnostics: ADR-0006 § 3 requires every field to report its
    source, and a caller rendering an admin screen shows the operator which
    layer they need to edit.
    """

    values: Mapping[str, Any]
    sources: Mapping[str, str]
    locked: frozenset[str]

    def get(self, field: str, default: Any = None) -> Any:
        return self.values.get(field, default)

    def source_of(self, field: str) -> str | None:
        return self.sources.get(field)


# ── Field mechanics ─────────────────────────────────────────────────────────


def _values_of(row: BrandProfileVersion | PlatformBrandProfile) -> dict[str, Any]:
    """Only the fields that participate in precedence.

    Restricted to `LOCKABLE_FIELDS` on purpose: `id`, `status` and
    `record_version` are row mechanics, and merging them across layers would
    produce a resolved brand carrying one layer's primary key.
    """
    return {
        field: getattr(row, field)
        for field in sorted(LOCKABLE_FIELDS)
        if getattr(row, field, None) is not None
        and not (field == "tagline" and getattr(row, field) == "")
    }


def _require_lockable(fields: Sequence[str]) -> tuple[str, ...]:
    unknown = tuple(sorted(set(fields) - LOCKABLE_FIELDS))
    if unknown:
        raise UnknownLockedFieldError(unknown)
    return tuple(sorted(set(fields)))


def _prepare_fields(
    fields: ProfileFields,
    clear_fields: tuple[str, ...],
    clearable: frozenset[str] = frozenset({"tagline"}),
) -> dict[str, Any]:
    """Validate the entire edit before entering the idempotency ledger.

    Explicit clearing removes an override; it does not suppress inheritance.
    Text is retained exactly, including empty strings and whitespace.
    """
    if not isinstance(clear_fields, tuple) or any(
        not isinstance(field, str) or field not in clearable for field in clear_fields
    ):
        raise ProfileRefusedError(
            "clear_fields may only name " + ", ".join(sorted(clearable))
        )
    if len(clear_fields) != len(set(clear_fields)):
        raise ProfileRefusedError("clear_fields cannot contain duplicate names")
    payload = fields.as_dict()
    if "tagline" in payload:
        tagline = payload["tagline"]
        if not isinstance(tagline, str) or len(tagline) > 255:
            raise ProfileRefusedError(
                "tagline must be a string of at most 255 characters"
            )
    both = sorted(set(payload) & set(clear_fields))
    if both:
        raise ProfileRefusedError(f"{both[0]} cannot be set and cleared together")
    validate_brand_values(payload)
    for field in clear_fields:
        payload[field] = None
    return payload


def resolve(
    layers: Sequence[tuple[str, BrandProfileVersion | PlatformBrandProfile]],
    *,
    include_legal: bool = False,
) -> ResolvedBrand:
    """Merge an ordered chain of `(level, profile)`, NARROWEST first.

    Each field is decided separately: the first non-null value wins, except where
    a level has LOCKED the field. A lock beats precedence at every level: if a
    broader level locks a field, narrower levels cannot supply it; if several
    levels lock it, the BROADEST wins. (The earlier rule let a narrow level's lock
    bind only the levels below it, so a reseller's value could beat the tenant's
    own locked one.) A locking level with no value of its own leaves the field to
    the levels broader than it.

    Legal identity is not merged: a legal name and address are read by level and
    always whole (`legal_values`). `include_legal` is only for a single layer
    (the platform host path), where no mixing is possible.
    """
    chain = list(layers)
    if include_legal and len(chain) > 1:
        raise ValueError("legal fields cannot be merged across levels")
    skip = frozenset() if include_legal else LEGAL_FIELDS

    holder: dict[str, int] = {}
    for index, (_, profile) in enumerate(chain):
        for field in set(profile.locked_fields or ()) & LOCKABLE_FIELDS:
            holder[field] = index  # later is broader: the broadest holder wins

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for index, (level, profile) in enumerate(chain):
        for field, value in _values_of(profile).items():
            if field in skip or field in values:
                continue
            if field in holder and index < holder[field]:
                continue  # narrower than the level that locked it
            values[field] = value
            sources[field] = level

    return ResolvedBrand(values=values, sources=sources, locked=frozenset(holder))


def resolvable_by(resolved: ResolvedBrand, *, scope_type: str) -> frozenset[str]:
    """Which fields a layer at `scope_type` may still change.

    Everything not locked by a higher-precedence layer. Exposed because an admin
    UI that offers an operator a field they cannot actually change is worse than
    one that hides it — the operator edits, saves, and sees no effect.
    """
    return frozenset(LOCKABLE_FIELDS - resolved.locked)


# ── Tenant plane ────────────────────────────────────────────────────────────


Scope = tuple[str, UUID | None]


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _require_person(saved_by: str) -> str:
    if not isinstance(saved_by, str) or not saved_by.strip():
        raise ProfileRefusedError("a brand save must name the person who made it")
    return saved_by


def _current_version(
    session: Session, head: BrandProfile
) -> BrandProfileVersion | None:
    return session.execute(
        select(BrandProfileVersion).where(
            BrandProfileVersion.profile_id == head.id,
            BrandProfileVersion.version == head.record_version,
        )
    ).scalar_one_or_none()


def _scope_clause(
    tenant_id: UUID, scope_type: str, scope_id: UUID | None
) -> tuple[Any, ...]:
    return (
        BrandProfile.tenant_id == tenant_id,
        BrandProfile.scope_type == scope_type,
        BrandProfile.scope_id == scope_id
        if scope_id is not None
        else BrandProfile.scope_id.is_(None),
    )


def _refuse_locked(
    session: Session,
    tenant_id: UUID,
    above: Sequence[Scope],
    wanted: set[str],
) -> None:
    """Refuse a save that supplies a field a broader level has locked.

    `above` is the caller's chain of broader levels, BROADEST first, so the level
    named in the refusal is the broadest holder. A lock on either legal field
    locks the pair.
    """
    for level, scope_id in above:
        head = session.execute(
            select(BrandProfile).where(
                *_scope_clause(tenant_id, level, scope_id),
                BrandProfile.status == ProfileStatus.ACTIVE.value,
            )
        ).scalar_one_or_none()
        if head is None:
            continue
        version = _current_version(session, head)
        locks = set(version.locked_fields or ()) if version else set()
        if locks & LEGAL_FIELDS:
            locks |= LEGAL_FIELDS
        hit = sorted(wanted & locks)
        if hit:
            raise LockedFieldError(field=hit[0], level=level)


def _refuse_second_active(
    session: Session, tenant_id: UUID, scope_type: str, scope_id: UUID | None
) -> None:
    other = session.execute(
        select(BrandProfile.id).where(
            *_scope_clause(tenant_id, scope_type, scope_id),
            BrandProfile.status == ProfileStatus.ACTIVE.value,
        )
    ).first()
    if other is not None:
        raise ProfileRefusedError(
            "this scope already has an active brand profile; retire it first"
        )


DETAILS_IN_USE_POINT: Final = "brand_profiles.details_in_use"


def _keep_what_is_used(
    session: Session,
    head: BrandProfile,
    values: Mapping[str, Any],
    status: str,
    previous: BrandProfileVersion | None,
) -> None:
    """A company's legal identity and tax number can't be taken away while
    another module needs them: its partner's ``in_use(db, tenant_id)``."""
    if head.tenant_id is None or previous is None or not previous.legal_name:
        return
    retired = status == ProfileStatus.RETIRED.value
    if not (retired or (previous.tax_number and not values.get("tax_number"))):
        return
    try:
        found = active_contributions(DETAILS_IN_USE_POINT)
    except ContributionError:
        return
    for entry in found:
        if entry.target.in_use(session, head.tenant_id):  # type: ignore[attr-defined]
            who = held_by(DETAILS_IN_USE_POINT, entry)
            raise ProfileRefusedError(
                "Invoices are being made with these details. Switch charging off "
                f"first. {who}".strip()
            )


def _write_version(
    session: Session,
    head: BrandProfile,
    *,
    values: Mapping[str, Any],
    locks: Sequence[str],
    status: str,
    saved_by: str,
    reason: str | None,
    previous: BrandProfileVersion | None,
) -> BrandProfileVersion:
    """Append the next complete version. The start time is the clock's: never
    earlier than the previous version, never chosen by the caller."""
    _keep_what_is_used(session, head, values, status, previous)
    started = datetime.now(UTC)
    if previous is not None:
        started = max(started, _utc(previous.started_at))
    head.record_version = (previous.version + 1) if previous is not None else 1
    head.status = status
    row = BrandProfileVersion(
        tenant_id=head.tenant_id,
        profile_id=head.id,
        version=head.record_version,
        started_at=started,
        saved_by=saved_by,
        reason=reason,
        status=status,
        locked_fields=list(locks),
        **{column: values.get(column) for column in VERSION_VALUE_COLUMNS},
    )
    session.add(row)
    session.flush()
    return row


def _values_from(version: BrandProfileVersion) -> dict[str, Any]:
    return {column: getattr(version, column) for column in VERSION_VALUE_COLUMNS}


@dataclass(frozen=True, slots=True)
class UpsertTenantProfileCommand:
    command_id: str
    tenant_id: UUID
    scope_type: str
    profile_code: str
    fields: ProfileFields
    #: The person saving. Required: every version records who made it.
    saved_by: str
    scope_id: UUID | None = None
    lock: Sequence[str] = ()
    clear_fields: tuple[str, ...] = ()
    #: A brand page saves live: a NEW profile starts active instead of draft.
    activate_on_create: bool = False
    #: The version the person opened. Required to change an existing profile; a
    #: second tab holding an older number is refused (`StaleVersionError`).
    expected_version: int | None = None
    reason: str | None = None
    #: The broader levels this scope sits under, BROADEST first, as
    #: `(level, scope_id)`. Used only to refuse a save a broader lock forbids.
    above: Sequence[Scope] = ()


def upsert_tenant_profile(db: Session, command: UpsertTenantProfileCommand) -> UUID:
    """Create or change a tenant-plane profile by appending a version.

    A new profile starts as `DRAFT`: it becomes resolvable only by an explicit
    activation. The change takes effect at once; there are no future dates and no
    back-dating.
    """
    saved_by = _require_person(command.saved_by)
    locks = _require_lockable(tuple(command.lock))
    payload = _prepare_fields(
        command.fields, command.clear_fields, TENANT_CLEARABLE_FIELDS
    )
    retired = sorted(set(payload) & RETIRED_TENANT_FIELDS)
    if retired:
        raise ProfileRefusedError(
            f"{', '.join(retired)} are display settings now, not brand values"
        )

    def handler(session: Session) -> Mapping[str, object]:
        head = session.execute(
            select(BrandProfile)
            .where(
                BrandProfile.tenant_id == command.tenant_id,
                BrandProfile.profile_code == command.profile_code,
            )
            .with_for_update()
        ).scalar_one_or_none()
        wanted = set(payload)
        if wanted & LEGAL_FIELDS:
            wanted |= LEGAL_FIELDS
        _refuse_locked(session, command.tenant_id, command.above, wanted)
        created = head is None
        if head is None:
            if command.expected_version is not None:
                raise StaleVersionError(expected=command.expected_version, current=0)
            head = BrandProfile(
                tenant_id=command.tenant_id,
                scope_type=command.scope_type,
                scope_id=command.scope_id,
                profile_code=command.profile_code,
                status=ProfileStatus.DRAFT.value,
                record_version=1,
            )
            if command.activate_on_create:
                _refuse_second_active(
                    session, command.tenant_id, command.scope_type, command.scope_id
                )
                head.status = ProfileStatus.ACTIVE.value
            session.add(head)
            session.flush()
            previous = None
            values: dict[str, Any] = {
                "display_name": str(payload.get("display_name") or command.profile_code)
            }
        else:
            if (head.scope_type, head.scope_id) != (
                command.scope_type,
                command.scope_id,
            ):
                raise ProfileRefusedError(
                    f"brand profile {command.profile_code!r} belongs to another scope"
                )
            if command.expected_version != head.record_version:
                raise StaleVersionError(
                    expected=command.expected_version, current=head.record_version
                )
            previous = _current_version(session, head)
            if previous is None:
                raise ProfileRefusedError("the current brand version is missing")
            values = _values_from(previous)
        values.update(payload)
        version = _write_version(
            session,
            head,
            values=values,
            locks=locks,
            status=head.status,
            saved_by=saved_by,
            reason=command.reason,
            previous=previous,
        )
        # No audit write here: see the note on AUDIT_ACTION_PLATFORM. The version
        # row IS the record of who changed what and when.
        return {"id": str(head.id), "created": created, "version": version.version}

    outcome = execute_once(
        db,
        tenant_id=command.tenant_id,
        scope=SCOPE_UPSERT_TENANT,
        key=command.command_id,
        operation=handler,
        fingerprint=fingerprint_of(
            {
                "tenant_id": command.tenant_id,
                "scope_type": command.scope_type,
                "scope_id": command.scope_id,
                "profile_code": command.profile_code,
                "fields": payload,
                "lock": locks,
                "clear_fields": command.clear_fields,
                "activate_on_create": command.activate_on_create,
                "saved_by": saved_by,
                "expected_version": command.expected_version,
                "reason": command.reason,
                "above": [list(item) for item in command.above],
            }
        ),
    )
    return UUID(str(outcome.result["id"]))


def _change_state(
    db: Session,
    *,
    command_id: str,
    tenant_id: UUID,
    profile_id: UUID,
    status: str,
    saved_by: str,
    expected_version: int,
    reason: str | None,
) -> None:
    person = _require_person(saved_by)

    def handler(session: Session) -> Mapping[str, object]:
        head = session.execute(
            select(BrandProfile)
            .where(BrandProfile.id == profile_id, BrandProfile.tenant_id == tenant_id)
            .with_for_update()
        ).scalar_one_or_none()
        if head is None:
            raise ProfileRefusedError(f"brand profile {profile_id} not found")
        if expected_version != head.record_version:
            raise StaleVersionError(
                expected=expected_version, current=head.record_version
            )
        previous = _current_version(session, head)
        if previous is None:
            raise ProfileRefusedError("the current brand version is missing")
        if status == ProfileStatus.ACTIVE.value:
            if not previous.display_name:
                raise ProfileRefusedError(
                    f"brand profile {head.profile_code!r} has no display name; a "
                    "brand with nothing to show is not activatable"
                )
            other = session.execute(
                select(BrandProfile.id).where(
                    *_scope_clause(tenant_id, head.scope_type, head.scope_id),
                    BrandProfile.status == ProfileStatus.ACTIVE.value,
                    BrandProfile.id != head.id,
                )
            ).first()
            if other is not None:
                raise ProfileRefusedError(
                    "this scope already has an active brand profile; retire it first"
                )
        _write_version(
            session,
            head,
            values=_values_from(previous),
            locks=previous.locked_fields or (),
            status=status,
            saved_by=person,
            reason=reason,
            previous=previous,
        )
        return {"id": str(head.id)}

    execute_once(
        db,
        tenant_id=tenant_id,
        scope=SCOPE_UPSERT_TENANT,
        key=command_id,
        operation=handler,
    )


def activate_tenant_profile(
    db: Session,
    *,
    command_id: str,
    tenant_id: UUID,
    profile_id: UUID,
    saved_by: str,
    expected_version: int,
    reason: str | None = None,
) -> None:
    """`draft | retired -> active`: the only way a profile becomes resolvable.
    One active profile per scope; the database enforces it too."""
    _change_state(
        db,
        command_id=command_id,
        tenant_id=tenant_id,
        profile_id=profile_id,
        status=ProfileStatus.ACTIVE.value,
        saved_by=saved_by,
        expected_version=expected_version,
        reason=reason,
    )


def retire_tenant_profile(
    db: Session,
    *,
    command_id: str,
    tenant_id: UUID,
    profile_id: UUID,
    saved_by: str,
    expected_version: int,
    reason: str | None = None,
) -> None:
    """`active -> retired`. Kept for history, never resolved again."""
    _change_state(
        db,
        command_id=command_id,
        tenant_id=tenant_id,
        profile_id=profile_id,
        status=ProfileStatus.RETIRED.value,
        saved_by=saved_by,
        expected_version=expected_version,
        reason=reason,
    )


def restore_tenant_profile_version(
    db: Session,
    *,
    command_id: str,
    tenant_id: UUID,
    profile_id: UUID,
    version: int,
    expected_version: int,
    saved_by: str,
    reason: str | None = None,
    above: Sequence[Scope] = (),
) -> None:
    """Make a NEW version from an old one. History is never rewritten; a field
    that a broader level has locked since then is refused like any other save."""
    person = _require_person(saved_by)

    def handler(session: Session) -> Mapping[str, object]:
        head = session.execute(
            select(BrandProfile)
            .where(BrandProfile.id == profile_id, BrandProfile.tenant_id == tenant_id)
            .with_for_update()
        ).scalar_one_or_none()
        if head is None:
            raise ProfileRefusedError(f"brand profile {profile_id} not found")
        if expected_version != head.record_version:
            raise StaleVersionError(
                expected=expected_version, current=head.record_version
            )
        old = session.execute(
            select(BrandProfileVersion).where(
                BrandProfileVersion.profile_id == head.id,
                BrandProfileVersion.version == version,
            )
        ).scalar_one_or_none()
        if old is None:
            raise ProfileRefusedError(f"brand version {version} not found")
        previous = _current_version(session, head)
        if previous is None:
            raise ProfileRefusedError("the current brand version is missing")
        restored = _values_from(old)
        current = _values_from(previous)
        if not restored.get("legal_name"):
            # An old version without a legal identity never blanks the current one.
            for name in LEGAL_FIELDS:
                if name in restored:
                    restored[name] = current[name]
        changed = {name for name in restored if restored[name] != current[name]}
        if changed & LEGAL_FIELDS:
            changed |= LEGAL_FIELDS
        _refuse_locked(session, tenant_id, above, changed)
        _write_version(
            session,
            head,
            values=restored,
            locks=previous.locked_fields or (),  # the CURRENT locks, not the old ones
            status=head.status,
            saved_by=person,
            reason=reason or f"restored from version {version}",
            previous=previous,
        )
        return {"id": str(head.id)}

    execute_once(
        db,
        tenant_id=tenant_id,
        scope=SCOPE_UPSERT_TENANT,
        key=command_id,
        operation=handler,
    )


def get_version(
    db: Session, *, tenant_id: UUID, profile_id: UUID, version: int
) -> BrandProfileVersion | None:
    return db.execute(
        select(BrandProfileVersion).where(
            BrandProfileVersion.tenant_id == tenant_id,
            BrandProfileVersion.profile_id == profile_id,
            BrandProfileVersion.version == version,
        )
    ).scalar_one_or_none()


def list_versions(
    db: Session, *, tenant_id: UUID, profile_id: UUID
) -> list[BrandProfileVersion]:
    """Newest first."""
    return list(
        db.execute(
            select(BrandProfileVersion)
            .where(
                BrandProfileVersion.tenant_id == tenant_id,
                BrandProfileVersion.profile_id == profile_id,
            )
            .order_by(BrandProfileVersion.version.desc())
        ).scalars()
    )


def _version_in_force(
    db: Session, head: BrandProfile, as_of: datetime | None
) -> BrandProfileVersion | None:
    if as_of is None:
        return _current_version(db, head)
    moment = _utc(as_of)
    return db.execute(
        select(BrandProfileVersion)
        .where(
            BrandProfileVersion.profile_id == head.id,
            BrandProfileVersion.started_at <= moment,
        )
        .order_by(BrandProfileVersion.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def _active_versions_at(
    db: Session,
    tenant_id: UUID,
    scope_type: str,
    scope_id: UUID | None,
    as_of: datetime | None,
) -> list[BrandProfileVersion]:
    statement = select(BrandProfile).where(
        *_scope_clause(tenant_id, scope_type, scope_id)
    )
    if as_of is None:
        statement = statement.where(BrandProfile.status == ProfileStatus.ACTIVE.value)
    found = []
    for head in db.execute(statement.order_by(BrandProfile.profile_code)).scalars():
        version = _version_in_force(db, head, as_of)
        if version is not None and version.status == ProfileStatus.ACTIVE.value:
            found.append(version)
    return found


def resolve_for_tenant(
    db: Session,
    *,
    tenant_id: UUID,
    chain: Sequence[Scope],
    as_of: datetime | None = None,
) -> ResolvedBrand:
    """Resolve a tenant's brand over a scope chain, NARROWEST first.

    Only ACTIVE profiles take part. `as_of` asks what was in force at that
    moment (a document keeps its identity): each profile is read at the version
    that had started by then, and counts only if that version was active.
    """
    layers: list[tuple[str, BrandProfileVersion | PlatformBrandProfile]] = []
    for scope_type, scope_id in chain:
        for version in _active_versions_at(db, tenant_id, scope_type, scope_id, as_of):
            layers.append((scope_type, version))
    return resolve(layers)


def legal_values(
    db: Session,
    *,
    tenant_id: UUID,
    scope_type: str,
    scope_id: UUID | None = None,
    as_of: datetime | None = None,
) -> LegalValues | None:
    """The legal identity held AT one level, whole, or `None`. Never a mix of
    levels, and never inherited: a level without its own pair answers `None`."""
    for version in _active_versions_at(db, tenant_id, scope_type, scope_id, as_of):
        name = (version.legal_name or "").strip()
        address = version.legal_address
        if name and address:
            return LegalValues(
                legal_name=name,
                legal_address=dict(address),
                tax_number=(version.tax_number or "").strip(),
                level=scope_type,
                version=version.version,
            )
    return None


# ── Platform plane ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class UpsertPlatformProfileCommand:
    command_id: str
    profile_code: str
    fields: ProfileFields
    lock: Sequence[str] = ()
    actor_admin_id: UUID | None = None
    clear_fields: tuple[Literal["tagline"], ...] = ()


def upsert_platform_profile(db: Session, command: UpsertPlatformProfileCommand) -> UUID:
    """Create or update a platform-plane (OEM / white-label) profile."""
    locks = _require_lockable(tuple(command.lock))
    payload = _prepare_fields(command.fields, command.clear_fields)

    def handler(session: Session) -> Mapping[str, object]:
        row = session.execute(
            select(PlatformBrandProfile).where(
                PlatformBrandProfile.profile_code == command.profile_code
            )
        ).scalar_one_or_none()
        created = row is None
        if row is None:
            row = PlatformBrandProfile(
                profile_code=command.profile_code,
                display_name=str(payload.get("display_name") or command.profile_code),
                status=ProfileStatus.DRAFT.value,
                record_version=1,
            )
            session.add(row)
        else:
            row.record_version += 1
        for field, value in payload.items():
            setattr(row, field, value)
        row.locked_fields = list(locks)
        session.flush()
        write_platform_audit_event(
            session,
            actor_admin_id=command.actor_admin_id,
            action=AUDIT_ACTION_PLATFORM,
            entity_type=_ENTITY_PLATFORM,
            entity_id=str(row.id),
            details={
                "profile_code": row.profile_code,
                "created": created,
                "locked_fields": list(locks),
                "record_version": row.record_version,
            },
        )
        return {"id": str(row.id)}

    outcome = execute_once_platform(
        db,
        scope=SCOPE_UPSERT_PLATFORM,
        key=command.command_id,
        operation=handler,
        fingerprint=fingerprint_of(
            {
                "profile_code": command.profile_code,
                "fields": payload,
                "lock": locks,
                "clear_fields": command.clear_fields,
                "actor_admin_id": command.actor_admin_id,
            }
        ),
    )
    return UUID(str(outcome.result["id"]))


def activate_platform_profile(
    db: Session,
    *,
    command_id: str,
    profile_id: UUID,
    actor_admin_id: UUID | None = None,
) -> None:
    """`draft | retired → active`."""

    def handler(session: Session) -> Mapping[str, object]:
        row = session.get(PlatformBrandProfile, profile_id)
        if row is None:
            raise ProfileRefusedError(f"platform brand profile {profile_id} not found")
        row.status = ProfileStatus.ACTIVE.value
        row.record_version += 1
        session.flush()
        write_platform_audit_event(
            session,
            actor_admin_id=actor_admin_id,
            action=AUDIT_ACTION_PLATFORM,
            entity_type=_ENTITY_PLATFORM,
            entity_id=str(row.id),
            details={"profile_code": row.profile_code, "status": row.status},
        )
        return {"id": str(row.id)}

    execute_once_platform(
        db, scope=SCOPE_UPSERT_PLATFORM, key=command_id, operation=handler
    )


def bind_host(
    db: Session,
    *,
    command_id: str,
    host: str,
    profile_id: UUID,
    is_canonical: bool = False,
    actor_admin_id: UUID | None = None,
) -> UUID:
    """Bind an already-NORMALISED host to a platform profile.

    Normalisation is the caller's: lowercased, punycode, no trailing dot.
    Normalising here would make this module a second authority on what a host is,
    and two normalisers eventually disagree — at which point one of them binds a
    host the other cannot find.

    This is host → BRAND, never host → TENANT. The kernel's `TenantDomain` owns
    the second question.
    """
    if host != host.strip().lower() or not host:
        raise HostBindingRefusedError(
            f"host {host!r} is not normalised; this module binds hosts and does "
            "not normalise them, because two normalisers eventually disagree"
        )

    def handler(session: Session) -> Mapping[str, object]:
        profile = session.get(PlatformBrandProfile, profile_id)
        if profile is None:
            raise HostBindingRefusedError(
                f"platform brand profile {profile_id} not found"
            )
        existing = session.execute(
            select(PlatformBrandHostBinding).where(
                PlatformBrandHostBinding.host == host
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.profile_id = profile_id
            existing.is_canonical = is_canonical
            session.flush()
            return {"id": str(existing.id)}
        row = PlatformBrandHostBinding(
            host=host, profile_id=profile_id, is_canonical=is_canonical
        )
        session.add(row)
        session.flush()
        write_platform_audit_event(
            session,
            actor_admin_id=actor_admin_id,
            action=AUDIT_ACTION_PLATFORM,
            entity_type=_ENTITY_PLATFORM,
            entity_id=str(profile_id),
            details={"host": host, "is_canonical": is_canonical},
        )
        return {"id": str(row.id)}

    outcome = execute_once_platform(
        db, scope=SCOPE_BIND_HOST, key=command_id, operation=handler
    )
    return UUID(str(outcome.result["id"]))


def resolve_by_host(db: Session, host: str) -> ResolvedBrand | None:
    """The OEM path: which brand does this host present?

    Answerable BEFORE any tenant is resolved, which is the whole reason a brand
    profile cannot be a tenant setting. Returns `None` for an unbound host —
    fail-open would mean serving whichever brand happened to be first.
    """
    binding = db.execute(
        select(PlatformBrandHostBinding).where(PlatformBrandHostBinding.host == host)
    ).scalar_one_or_none()
    if binding is None:
        return None
    profile = db.get(PlatformBrandProfile, binding.profile_id)
    if profile is None or profile.status != ProfileStatus.ACTIVE.value:
        return None
    return resolve([("platform", profile)], include_legal=True)


def get_platform_profile(db: Session, profile_code: str) -> PlatformBrandProfile | None:
    return db.execute(
        select(PlatformBrandProfile).where(
            PlatformBrandProfile.profile_code == profile_code
        )
    ).scalar_one_or_none()


__all__ = [
    "AUDIT_ACTION_PLATFORM",
    "SCOPE_BIND_HOST",
    "SCOPE_UPSERT_PLATFORM",
    "SCOPE_UPSERT_TENANT",
    "BrandProfileError",
    "ResolvedBrand",
    "UpsertPlatformProfileCommand",
    "UpsertTenantProfileCommand",
    "activate_platform_profile",
    "activate_tenant_profile",
    "bind_host",
    "get_platform_profile",
    "resolvable_by",
    "resolve",
    "resolve_by_host",
    "resolve_for_tenant",
    "upsert_platform_profile",
    "upsert_tenant_profile",
]
