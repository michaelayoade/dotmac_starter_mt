"""Settings spec registry + tenant -> platform -> default resolver.

Lives in `dotmac_kernel`, not in a feature package: features may never import
each other, and both the `settings` and `custom_fields` features consume
`resolve_value`. A feature's own spec module DECLARES its `SettingSpec`
instances and calls `register_specs` at import time; this module owns the
registry *mechanism* (register/get/all), resolution, and the upsert/ensure
helpers over `dotmac_kernel.settings_models.DomainSetting`.

Which domains a spec may name is declared on module manifests and enforced on
the write path — see `dotmac_kernel.setting_domains`.

**Any cache added over these reads must be tenant-scoped in the key.** A key of
the shape `settings:{domain}:{key}` is correct for a single-scope settings
table and a cross-tenant leak here, where `domain_settings` rows are
tenant-scoped and Redis is shared across every worker. A cache must therefore
take a REQUIRED tenant argument (never an optional one defaulting to
unscoped), carry the scope in a form a tenant cannot occupy
(`…:tenant=<uuid>` vs a literal `…:platform`), expose the platform read as a
SEPARATELY NAMED function rather than `tenant_id=None` through the shared one,
and invalidate scope-correctly. `resolve_value(..., tenant_id=None)` is the
platform path through the shared function today, so that split has to land
WITH the cache, not after it.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from types import MappingProxyType
from typing import Any, Final, Generic, TypeVar, cast
from uuid import UUID

from sqlalchemy import Select, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_kernel.config import settings
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.setting_domains import active_setting_domains
from dotmac_kernel.setting_scopes import (
    PERSON as PERSON_SCOPE,
)
from dotmac_kernel.setting_scopes import (
    SettingScope,
    active_scope_kinds,
    resolution_chain,
)
from dotmac_kernel.setting_value_types import (
    SettingValueType,
    UndeclaredValueTypeError,
    active_setting_value_types,
)
from dotmac_kernel.settings_cache import MISS as _CACHE_MISS
from dotmac_kernel.settings_cache import cached as _cached
from dotmac_kernel.settings_cache import invalidate as _invalidate_cache
from dotmac_kernel.settings_cache import store_resolved as _store_resolved
from dotmac_kernel.settings_crypto import (
    SettingPlace,
    decrypt_value,
    encrypt_value,
    looks_encrypted,
)
from dotmac_kernel.settings_models import (
    PERSONAL_DOMAIN,
    DomainSetting,
    DomainSettingHistory,
    SettingChangeAction,
    SettingDomain,
)

# Sentinel distinguishing "no default kwarg passed" from "default=None was
# passed explicitly" in resolve_value.
logger = logging.getLogger(__name__)

# The Python type a setting's values resolve to. See `SettingSpec`.
T = TypeVar("T")

_UNSET = object()

# What determined a resolved value: the SCOPE KIND of the row that won, or
# `default` when no row did. Never `env` — see `seed_settings_from_env`.
#
# A plain `str` rather than a closed Literal, because the set of scope kinds is
# itself declared; the kernel's two still render as "tenant" and "platform".
SettingSource = str


@dataclass(frozen=True, slots=True)
class SettingChangeContext:
    """Who is making a settings change, and on what request.

    Passed to the writers so the history row records it. Every field is
    optional because a seed, a migration or a CLI genuinely has no actor, and
    recording "unknown" honestly is better than inventing one.

    Frozen, and every field a scalar — no mutable container to be shared
    between two changes and then edited.
    """

    actor_party_id: UUID | None = None
    reason: str | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    request_id: str | None = None
    #: ONE moment shared by every setting a page saves together, so the history
    #: rows (one per setting) read, and restore, as one change. ``None`` keeps
    #: the per-row time of a single-setting write.
    changed_at: datetime | None = None


#: The actor string recorded on a row `seed_settings_from_env` creates.
#:
#: `changed_by_party_id` stays NULL: no person did this, and
#: `SettingChangeContext` is right that recording no actor is better than
#: inventing one. But "no actor" is not the same as "no provenance" — a row
#: that appeared on a boot with nothing explaining it is indistinguishable
#: from one an operator typed, which is the question the history table exists
#: to answer. This is a stable, greppable prefix rather than prose so an
#: operator can find every env-seeded row.
BOOTSTRAP_PROVENANCE: Final = "system:settings-env-bootstrap"


#: The reason on a creating line where the writer named nobody and nothing.
UNNAMED_SAVE: Final = "saved without a named person or reason"


def bootstrap_change_context(env_var: str) -> SettingChangeContext:
    """Provenance for a bootstrap-created row: the system and the variable NAME.

    The variable's VALUE never appears here. That is not merely convention: for
    a secret spec `DomainSettingHistory` already writes NULL value columns and
    records `secret_changed` instead, precisely so a rotated credential does not
    outlive its rotation in the history table — and a reason string carrying the
    value would walk straight around that. ADR-0009's "a secret is held, never
    copied" applies to the audit trail too.
    """
    return SettingChangeContext(reason=f"{BOOTSTRAP_PROVENANCE} env_var={env_var}")


@dataclass(frozen=True)
class SettingSpec(Generic[T]):
    """Declares one (domain, key) setting: its type, default, and constraints.

    Generic in the PYTHON type its values resolve to, so a caller gets that type
    rather than `Any`:

        REGISTRATION_POLICY: SettingSpec[str] = SettingSpec(
            domain=SettingDomain.auth, key="registration_policy",
            value_type=SettingValueType("string"), default="closed",
        )
        policy = resolve(db, REGISTRATION_POLICY, tenant_id=tenant.id)  # -> str

    `value_type` stays the RUNTIME declaration — it decides storage and
    coercion, and the registries validate it. `T` is the static shadow of the
    same fact. They are two views of one decision, which is why `default: T`
    ties them together: a spec whose default does not fit its parameter is a
    type error at the declaration, where it is cheap.

    If a setting can genuinely be absent, say so — `SettingSpec[str | None]`
    with `default=None`. That is a real property of the setting, and making the
    author write it is the point: the old `default: object | None` let every
    spec be silently optional.
    """

    domain: SettingDomain
    key: str
    value_type: SettingValueType
    default: T
    label: str | None = None
    # Prose shown beside `label` on the settings screen. A setting an operator
    # cannot interpret is a setting they will not touch.
    description: str | None = None
    # Environment variable that BOOTSTRAPS this setting's platform row on first
    # start — see `seed_settings_from_env`. It is NOT consulted at read time.
    #
    # A live env fallback makes resolution depend on process environment rather
    # than on data: two workers with different environments answer the same
    # question differently and silently, the value has no history and no owner,
    # and restoring the database does not reproduce it. Seeding a real row
    # instead keeps one authority, gives the value an audit trail, and makes
    # every process agree. (`dotmac_sub` reached this rule first; the kernel
    # had the weaker behaviour.)
    env_var: str | None = None
    # The SCOPE KIND at which this setting must be configured, or None if it is
    # optional. `"platform"` means the deployment cannot run without it, and is
    # checked at startup. A finer kind — `"tenant"`, `"site"` — means each
    # instance of that level must have its own value, which startup cannot check
    # because instances come and go long after boot; callers ask
    # `missing_required_settings` for one scope when it matters (provisioning a
    # tenant, opening a site).
    #
    # A bool could only ever express the deployment case, which is why "every
    # tenant must set a billing contact" had no way to be stated.
    required_at: str | None = None
    # Whether a less-specific scope's value is a valid answer for this
    # setting. True for nearly everything — a preference, threshold, format or
    # toggle set for the deployment is a real answer for a tenant that has not
    # overridden it.
    #
    # False for a value that IDENTIFIES something belonging to one scope: a
    # ledger account, a bank account, a warehouse, an external system's id. A
    # fallback is the claim that a less-specific value answers the question,
    # and for those it does not — there is no "default GL account", and
    # inheriting one means posting to another tenant's books. `dotmac_erp` has
    # eight such settings and guards exactly one of them, by hand, in the one
    # caller whose author thought of it.
    #
    # Pair with `required_at` to get "must be set here, no fallback, fail
    # loudly", which is what an identifier almost always wants.
    inherits: bool = True
    allowed: set[str] | None = None
    min_value: int | None = None
    max_value: int | None = None
    is_secret: bool = False
    validator: Callable[[object], None] | None = None
    # What a READ checks, when it must be looser than a write: a stored row that
    # is already imperfect (a retired word id) is still read safely, while every
    # write path goes through `validator` and stays strict. None: same as write.
    read_validator: Callable[[object], None] | None = None
    # A check on WRITE that needs the database (and so the tenant): another
    # stored row decides whether this value is acceptable. Raises ValueError.
    write_check: Callable[[Any, UUID | None, object], None] | None = None
    # What a person may choose, asked of the database: ``(db, tenant_id)`` to
    # ``(value, name)`` pairs. A settings page draws the choice and says a stored
    # value that is none of them; ``write_check`` is what refuses a new one.
    choices: Callable[[Any, UUID | None], Sequence[tuple[str, str]]] | None = None
    # A setting a module's own COMMAND governs (an enable switch, frozen rules):
    # ``owned_by`` names the command and ``change_in`` says where a person changes
    # it. The generic settings writer refuses it on every road and names the
    # place; the module's command writes it directly. Both or neither.
    owned_by: str | None = None
    change_in: str | None = None


_REGISTRY: dict[tuple[SettingDomain, str], SettingSpec[Any]] = {}


class DuplicateSettingSpecError(ValueError):
    """Two modules declared the same setting with different definitions."""


class InvalidSpecDefaultError(ValueError):
    """A spec's own default violates the spec's own constraints."""


class StrictSettingResolutionReason(str, Enum):
    """Bounded diagnostics for a strict read; never stored value text."""

    UNDECLARED_SPEC = "undeclared_spec"
    SPEC_MISMATCH = "spec_mismatch"
    INVALID_SCOPE = "invalid_scope"
    READ_FAILED = "read_failed"
    EXTRACTION_FAILED = "extraction_failed"
    TYPE_UNAVAILABLE = "type_unavailable"
    INVALID_VALUE = "invalid_value"
    NO_VALUE = "no_value"


class StrictSettingResolutionError(ValueError):
    """A strict read refused; only declaration names and a reason are exposed.

    No scope identifiers, stored values, SQL parameters or underlying exception
    text are retained. Callers decide how refusal affects their operation.
    """

    def __init__(
        self,
        *,
        domain: str,
        key: str,
        scope_kind: str,
        reason: StrictSettingResolutionReason,
    ) -> None:
        self.domain = domain
        self.key = key
        self.scope_kind = scope_kind
        self.reason = reason
        super().__init__(f"setting {domain}/{key} at {scope_kind}: {reason.value}")


class _StrictValueError(ValueError):
    def __init__(self, reason: StrictSettingResolutionReason) -> None:
        self.reason = reason
        super().__init__(reason.value)


def _fingerprint(spec: SettingSpec[Any]) -> tuple[object, ...]:
    """What makes two declarations of one setting the SAME declaration.

    Re-importing a spec module (a test reload, a module imported twice through
    different paths) builds an equal-but-not-identical `SettingSpec`, and its
    `validator` is a fresh function object every time — so plain equality would
    reject legitimate re-registration. Validators are compared by qualified name
    instead: same function, same declaration.
    """
    return (
        str(spec.domain),
        spec.key,
        str(spec.value_type),
        repr(spec.default),
        spec.label,
        spec.description,
        spec.env_var,
        spec.required_at,
        spec.inherits,
        tuple(sorted(spec.allowed)) if spec.allowed else None,
        spec.min_value,
        spec.max_value,
        spec.is_secret,
        spec.owned_by,
        spec.change_in,
        getattr(spec.validator, "__qualname__", None),
        getattr(spec.read_validator, "__qualname__", None),
        getattr(spec.write_check, "__qualname__", None),
        getattr(spec.choices, "__qualname__", None),
    )


def _validate_default(spec: SettingSpec[Any]) -> None:
    """A spec's default must satisfy the spec's own constraints.

    Otherwise resolution's degrade-to-default path returns a value the spec
    forbids — silently, and for every reader. Checked at registration because it
    is a property of the DECLARATION, knowable without a database or a request.

    `default=None` is legitimate and skipped: a setting that must be configured
    (`required_at`) has no sensible built-in default.
    """
    if spec.default is None:
        return
    try:
        validate_spec_value(spec, spec.default)
    except BadRequestError as exc:
        raise InvalidSpecDefaultError(
            f"setting {spec.domain.value}/{spec.key} declares a default its own "
            f"spec rejects: {exc}. Resolution degrades to this default, so every "
            "reader would silently receive a forbidden value."
        ) from None


def register_specs(specs: list[SettingSpec]) -> None:
    """Add/overwrite specs in the module-level registry, keyed by (domain, key).

    Called by a feature's spec module at import time. Idempotent —
    re-registering the same (domain, key) overwrites the prior spec, so
    re-importing a spec module (e.g. under test reload) is harmless.

    Domains are NOT validated here. Registration happens at import time, before
    any registry is installed, and the registry is a property of ONE assembly
    while `_REGISTRY` is process-global — a spec module imported by the test
    suite would otherwise break an unrelated assembly's boot. The write path
    (`upsert_by_key`/`ensure_by_key`) is the enforcement point, exactly as it
    is for audit actions; `tests/architecture/test_manifest_declarations.py`
    checks the real assembly's specs against its declarations.
    """
    for spec in specs:
        existing = _REGISTRY.get((spec.domain, spec.key))
        if existing is not None and _fingerprint(existing) != _fingerprint(spec):
            raise DuplicateSettingSpecError(
                f"setting {spec.domain.value}/{spec.key} is declared twice with "
                "different definitions — whichever module imported last would "
                "silently win, so the effective spec would depend on import "
                "order. Every other registry in the kernel fails here; this one "
                "used to overwrite quietly."
            )
        _validate_default(spec)
        _REGISTRY[(spec.domain, spec.key)] = spec


def all_specs() -> list[SettingSpec[Any]]:
    return list(_REGISTRY.values())


def tenant_visible_specs() -> list[SettingSpec[Any]]:
    """Every spec a tenant settings page, search, export or history may show:
    all but the `personal` area, which holds one person's own choices."""
    return [spec for spec in _REGISTRY.values() if spec.domain != PERSONAL_DOMAIN]


def get_spec(domain: SettingDomain, key: str) -> SettingSpec:
    """Look up a registered spec. Raises `KeyError` if unregistered.

    The settings admin API catches this and maps it to `NotFoundError`.
    """
    try:
        return _REGISTRY[(domain, key)]
    except KeyError:
        raise KeyError(f"No registered setting spec for {domain.value}/{key}") from None


def _scope_for(
    tenant_id: UUID | None | object, scope: SettingScope | None
) -> SettingScope:
    """Normalise the two ways a caller can name a scope into one.

    `scope=` is the real parameter. `tenant_id=` is the shorthand that predates
    scope depth and still covers the common case; it is kept because it reads
    well at a call site that genuinely means "this tenant", not for
    compatibility alone. Passing both is a caller error rather than a merge,
    because there is no sensible answer to which one wins.
    """
    if scope is not None:
        if tenant_id is not _UNSET:
            raise TypeError(
                "pass either tenant_id= or scope=, not both — they name the "
                "same thing and there is no rule for which would win"
            )
        return scope
    resolved = None if tenant_id is _UNSET else tenant_id
    if resolved is None:
        return SettingScope.platform()
    return SettingScope.tenant(cast("UUID", resolved))


def _require_matching_scope(domain: SettingDomain, scope: SettingScope) -> None:
    """The person scope belongs to the `personal` domain and nothing else does.

    A person row in a tenant domain could be read by nothing and listed by
    everything; a tenant row in `personal` would be one person's choice made for
    everybody. Both are refused at the writers."""
    is_person = scope.kind == PERSON_SCOPE
    is_personal = str(domain) == str(PERSONAL_DOMAIN)
    if is_person != is_personal:
        raise BadRequestError(
            "the person scope is for the personal settings area, and the "
            "personal area is written only at the person scope"
        )


def _at_scope(
    statement: Select[Any], domain: SettingDomain, key: str, scope: SettingScope
) -> Select[Any]:
    """Shared active-row predicates for ORM reads and fresh scalar snapshots."""
    statement = (
        statement.where(DomainSetting.domain == domain)
        .where(DomainSetting.key == key)
        .where(DomainSetting.scope_kind == scope.kind)
        .where(DomainSetting.is_active == True)  # noqa: E712
    )
    # `IS NULL` rather than `== None`: SQL equality against NULL is never true,
    # so a platform row would be invisible to its own lookup.
    statement = statement.where(
        DomainSetting.tenant_id.is_(None)
        if scope.tenant_id is None
        else DomainSetting.tenant_id == scope.tenant_id
    )
    statement = statement.where(
        DomainSetting.scope_id.is_(None)
        if scope.scope_id is None
        else DomainSetting.scope_id == scope.scope_id
    )
    return statement


def _select_row(
    db: Session, domain: SettingDomain, key: str, scope: SettingScope
) -> DomainSetting | None:
    """The active row at this scope, or None (inactive rows are absent)."""
    return db.scalars(_at_scope(select(DomainSetting), domain, key, scope)).first()


@dataclass(frozen=True, slots=True)
class _SettingSnapshot:
    value_json: object | None
    value_text: str | None
    is_secret: bool
    tenant_id: UUID | None
    scope_kind: str
    scope_id: UUID | None
    domain: str
    key: str


def _select_snapshot(
    db: Session, domain: SettingDomain, key: str, scope: SettingScope
) -> _SettingSnapshot | None:
    # Selecting COLUMNS avoids the identity map entirely. populate_existing
    # would overwrite the caller's pending edits, which a read must not do.
    row = db.execute(
        _at_scope(
            select(
                DomainSetting.value_json,
                DomainSetting.value_text,
                DomainSetting.is_secret,
                DomainSetting.tenant_id,
                DomainSetting.scope_kind,
                DomainSetting.scope_id,
                DomainSetting.domain,
                DomainSetting.key,
            ),
            domain,
            key,
            scope,
        )
    ).first()
    return None if row is None else _SettingSnapshot(*row)


def _winning_row(
    db: Session, spec: SettingSpec[Any], target: SettingScope, *, fresh: bool = False
) -> tuple[DomainSetting | _SettingSnapshot | None, SettingSource]:
    """One chain walk for both compatibility and strict single-key reads."""
    chain = (
        resolution_chain(target, active_scope_kinds()) if spec.inherits else (target,)
    )
    for candidate in chain:
        row = (
            _select_snapshot(db, spec.domain, spec.key, candidate)
            if fresh
            else _select_row(db, spec.domain, spec.key, candidate)
        )
        if row is not None:
            return row, candidate.kind
    return None, "default"


def _extract_raw(setting: DomainSetting | _SettingSnapshot | None) -> object | None:
    """The stored value, decrypted when the row holds a secret.

    `value_json` is never encrypted: only `value_text` carries a secret, since
    a secret is a scalar credential and a JSON blob of them would need per-field
    handling this deliberately does not have. `decrypt_value` passes plaintext
    through, so a row written before a key existed still resolves.
    """
    if setting is None:
        return None
    if setting.value_json is not None:
        return setting.value_json
    if setting.is_secret:
        return decrypt_value(setting.value_text, place=SettingPlace.of(setting))
    return setting.value_text


def _coerce(value_type: SettingValueType, raw: object) -> object | None:
    """Read a stored value through its type's own spec.

    One line, because the type owns its encoding — `dotmac_kernel
    .setting_value_types.ValueTypeSpec.from_storage`. This used to be an
    if-ladder that knew every type, one of three such ladders.

    An UNDECLARED type reads as `None` rather than raising: the caller is the
    read path, which degrades to the spec default, and a row whose type a
    deployment no longer declares must not take down every request.
    """
    if raw is None:
        return None
    try:
        spec = active_setting_value_types().require(value_type)
    except UndeclaredValueTypeError:
        return None
    return spec.from_storage(raw)


# Per-deployment default values, keyed "<domain>/<key>", installed from the
# assembly spec by `create_app`. Empty until a product declares any.
#
# These LOSE to every stored row and WIN over the spec's own fallback. That
# direction is the whole point: a deployment states its intent, an operator's
# stored value still overrides it, and the settings screen never lies about
# what is in effect. The inverse — a profile value beating a stored row — is
# the defect ADR-0011 removed from `env_var`, and it would be no better here.
_profile_defaults: dict[str, object] = {}


def install_setting_defaults(defaults: Mapping[str, object]) -> None:
    """Install the deployment profile's declared defaults (called by
    `create_app`). Replaces any previously installed set."""
    global _profile_defaults
    _profile_defaults = dict(defaults)


def active_setting_defaults() -> Mapping[str, object]:
    """The installed profile defaults. Read-only view for callers and tests."""
    return MappingProxyType(_profile_defaults)


def _profile_default(spec: SettingSpec[Any]) -> tuple[object | None, bool]:
    """The profile's default for `spec`, and whether one was declared.

    Returns the flag separately because a declared default of `None`, `0`,
    `False` or `""` is a real answer, and `is None` cannot distinguish it from
    "not declared".
    """
    composite = f"{spec.domain}/{spec.key}"
    if composite not in _profile_defaults:
        return None, False
    return _profile_defaults[composite], True


def _check_against_spec(
    spec: SettingSpec[Any], raw: object
) -> tuple[object | None, str | None]:
    """Coerce `raw` and check it against the spec. Returns `(value, error)`.

    `error` is None when the value is usable. This says WHY a stored value is
    unusable rather than silently substituting the default, which is the
    difference between what resolution needs and what an editor needs — see
    `stored_at`.

    One implementation, used by both. Two copies of these rules would drift,
    and an admin screen disagreeing with the resolver about whether a value is
    valid is worse than either answer alone.
    """
    value = _coerce(spec.value_type, raw)
    if value is None:
        return None, f"not readable as {spec.value_type}"
    if spec.allowed is not None and value not in spec.allowed:
        return None, f"not one of {sorted(spec.allowed)}"
    if isinstance(value, int) and not isinstance(value, bool):
        if spec.min_value is not None and value < spec.min_value:
            return None, f"below the minimum of {spec.min_value}"
        if spec.max_value is not None and value > spec.max_value:
            return None, f"above the maximum of {spec.max_value}"
    check = spec.read_validator or spec.validator
    if check is not None:
        try:
            check(value)
        except ValueError as exc:
            return None, str(exc)
    return value, None


def _finish(
    spec: SettingSpec[Any],
    raw: object | None,
    source: SettingSource,
    *,
    strict: bool = False,
    row_present: bool = False,
) -> tuple[object, SettingSource]:
    """Turn a raw stored value into the resolved one: coercion, constraint
    checks, and the degrade-to-default rule.

    Shared by the single-key and bulk paths deliberately. Two copies of these
    rules would drift, and the drift would be invisible — a page reading twenty
    settings in bulk would quietly answer differently from the same settings
    read one at a time.

    The strict policy refuses an unusable winner instead of degrading it.
    `row_present` distinguishes absence from a row containing no usable value;
    only absence may select a profile/spec default under that policy.
    """
    if strict and row_present and raw is None:
        raise _StrictValueError(StrictSettingResolutionReason.NO_VALUE)
    if raw is None:
        # The deployment's declared answer, before the module's fallback. Both
        # the single-key and bulk paths reach this, so a settings screen and a
        # business read cannot disagree about which level supplied a value.
        profile_value, declared = _profile_default(spec)
        if declared:
            raw, source = profile_value, "profile"
        else:
            raw, source = spec.default, "default"

    if raw is None:
        if strict:
            raise _StrictValueError(StrictSettingResolutionReason.NO_VALUE)
        value = None
    else:
        value, error = _check_against_spec(spec, raw)
        if error is not None:
            if strict:
                raise _StrictValueError(StrictSettingResolutionReason.INVALID_VALUE)
            # Unusable stored value — degrade to the default rather than
            # surface something the spec says is impossible. `stored_at`
            # exists because this makes the bad row invisible to an editor.
            value, source = spec.default, "default"

    if isinstance(value, dict | list):
        # A MUTABLE resolved value may be the shared `spec.default` object, so
        # every caller must get an independent copy.
        value = copy.deepcopy(value)
    return value, source


@dataclass(frozen=True, slots=True)
class StoredSetting:
    """What is PERSISTED at one scope — not what resolves.

    An editor and a reader ask different questions, and conflating them
    produces two specific bugs.

    **An inherited value shown in an edit box becomes an accidental override.**
    Populate the form from `resolve_value` and a tenant with no row of its own
    sees the platform value; saving that form writes a tenant row nobody asked
    for, and nothing on screen changed to warn them.

    **An invalid stored value is invisible.** Resolution degrades a row that
    fails its spec all the way to the default and reports `source="default"`,
    so a screen built on resolution shows a healthy-looking default while the
    bad row persists — unshowable and therefore unfixable. `valid`/`error`
    exist for exactly that row.
    """

    domain: str
    key: str
    # The scope this row lives at. A row is returned only from the scope asked
    # for: `stored_at` never walks the chain, because "does THIS tenant have an
    # override" is the question an editor needs answered.
    scope_kind: str
    raw: object | None
    valid: bool
    error: str | None
    is_secret: bool

    @property
    def redacted(self) -> bool:
        """True when `raw` is withheld because the setting holds a secret."""
        return self.is_secret


def stored_at(
    db: Session,
    domain: SettingDomain,
    key: str,
    *,
    scope: SettingScope,
) -> StoredSetting | None:
    """The row stored AT `scope`, or None when there is none.

    Never walks the resolution chain. `None` means "no override here", which is
    what an editor must distinguish from "the inherited value happens to equal
    this" — and what `resolve_with_source` cannot tell you without inference.

    `raw` is the value as stored, uncoerced, so an operator can see and repair
    something the spec rejects. **For a secret it is always None**: a settings
    screen must not echo a stored credential, and this returning a
    `StoredSetting` at all already answers the only question the form needs —
    whether a value is set.

    Validity is judged by the same `_check_against_spec` resolution uses, so an
    admin screen and the resolver cannot disagree about whether a value is
    usable.
    """
    row = _select_row(db, domain, key, scope)
    if row is None:
        return None

    try:
        spec = get_spec(domain, key)
    except KeyError:
        # A row whose spec is gone — a retired setting, or one belonging to a
        # module this deployment no longer installs. Worth showing, since it is
        # exactly the row an operator may want to delete, but nothing can be
        # said about its validity.
        return StoredSetting(
            domain=str(domain),
            key=key,
            scope_kind=scope.kind,
            raw=None if row.is_secret else _extract_raw(row),
            valid=False,
            error="no registered spec declares this setting",
            is_secret=bool(row.is_secret),
        )

    raw = _extract_raw(row)
    # Annotated: the first branch would otherwise narrow `error` to `str`, and
    # the second assigns `str | None`.
    value: object | None
    error: str | None
    if raw is None:
        value, error = None, "the row holds no value"
    else:
        value, error = _check_against_spec(spec, raw)
    return StoredSetting(
        domain=str(domain),
        key=key,
        scope_kind=scope.kind,
        raw=None if spec.is_secret else raw,
        valid=error is None and value is not None,
        error=error,
        is_secret=spec.is_secret,
    )


def resolve_with_source(
    db: Session,
    domain: SettingDomain,
    key: str,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
    default: object = _UNSET,
) -> tuple[object, SettingSource]:
    """Resolve a setting value AND where it came from: tenant, platform, or default.

    Same precedence/coercion/fallback semantics as `resolve_value` (which now
    delegates here, keeping its signature and behavior identical) — see that
    docstring for the resolution rules. `source` reflects the ROW that
    actually determined the returned value: if a tenant or platform row
    exists but fails coercion/`allowed`/range/`validator` validation,
    resolution falls back to the spec default and `source` is `"default"`
    too (a bad stored value degrades all the way to the safe default, not to
    "the row exists but we ignored it").

    Added for the settings admin API (`GET /settings/{domain}`), which must
    tell callers whether a value is tenant-overridden, platform-default, or
    the spec's built-in default (e.g. to mask secrets only when a real row
    value is shown, not when displaying the default).
    """
    target = _scope_for(tenant_id, scope)
    try:
        spec = get_spec(domain, key)
    except KeyError:
        if default is not _UNSET:
            # Nothing is cached here: this path never touches the database, so
            # there is no read to save.
            return default, "default"
        raise

    hit = _cached(domain, key, scope=target)
    if hit is not _CACHE_MISS:
        return cast("tuple[object, SettingSource]", hit)

    row, source = _winning_row(db, spec, target)

    value, source = _finish(spec, _extract_raw(row), source)

    _store_resolved(
        domain,
        key,
        scope=target,
        value=value,
        source=source,
        is_secret=spec.is_secret,
    )
    return value, source


def resolve(
    db: Session,
    spec: SettingSpec[T],
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
) -> T:
    """Resolve `spec` and return its DECLARED type, not `Any`.

    This is the read a product should write. The spec is the key, so the type
    travels with it and every call site is checked:

        limit = resolve(db, CUSTOM_FIELD_LIMIT, tenant_id=tenant.id)  # -> int

    Prefer this over `resolve_value` wherever the setting is known at the call
    site — which is everywhere except the settings screen, whose whole job is
    resolving keys chosen at runtime.

    `Any` propagates: a value typed `Any` silently disables checking in the
    expression it flows into, so one untyped read costs the type-safety of
    everything downstream of it. That is why this exists and why
    `resolve_value` now returns `object`.

    The cast is the one honest place for it. Coercion is driven by the runtime
    `value_type` registry, which cannot be proven to the type checker to agree
    with `T` — so the guarantee is anchored where the two are tied together:
    `default: T` on the spec, checked at declaration.
    """
    value, _source = resolve_with_source(
        db, spec.domain, spec.key, tenant_id=tenant_id, scope=scope
    )
    return cast("T", value)


def resolve_strict(db: Session, spec: SettingSpec[T], *, scope: SettingScope) -> T:
    """Read a fresh, validated value or raise `StrictSettingResolutionError`.

    Requires a matching registered declaration and explicit declared scope.
    The first active row wins (respecting `inherits`); an invalid winner never
    falls through. Only absent rows select profile then spec defaults, which
    must also validate and be non-null. The read bypasses cache reads/writes
    and ORM identity state, without flushing or completing the caller session.

    Fresh means database columns visible under the caller's transaction
    isolation, not a globally linearized configuration change. No environment
    fallback, session creation, commit or rollback is performed.
    """
    reason = StrictSettingResolutionReason.UNDECLARED_SPEC
    scope_kind = scope.kind if isinstance(scope, SettingScope) else "invalid"
    try:
        registered = get_spec(spec.domain, spec.key)
        reason = StrictSettingResolutionReason.SPEC_MISMATCH
        if _fingerprint(registered) != _fingerprint(spec):
            raise _StrictValueError(reason)
        reason = StrictSettingResolutionReason.INVALID_SCOPE
        if not isinstance(scope, SettingScope):
            raise _StrictValueError(reason)
        active_scope_kinds().require(scope.kind)
        reason = StrictSettingResolutionReason.TYPE_UNAVAILABLE
        active_setting_value_types().require(registered.value_type)
        with db.no_autoflush:
            reason = StrictSettingResolutionReason.READ_FAILED
            row, source = _winning_row(db, registered, scope, fresh=True)
            reason = StrictSettingResolutionReason.EXTRACTION_FAILED
            raw = _extract_raw(row)
            reason = StrictSettingResolutionReason.INVALID_VALUE
            value, _source = _finish(
                registered, raw, source, strict=True, row_present=row is not None
            )
        return cast("T", value)
    except _StrictValueError as exc:
        failure_reason = exc.reason
    except Exception:
        # Drivers, decryptors, type codecs and validators may include values
        # in exception text. Never retain their exception or traceback chain.
        failure_reason = reason
    # Raise OUTSIDE the handler: even __context__ must not retain the failure.
    raise StrictSettingResolutionError(
        domain=str(spec.domain),
        key=spec.key,
        scope_kind=scope_kind,
        reason=failure_reason,
    ) from None


def resolve_value(
    db: Session,
    domain: SettingDomain,
    key: str,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
    default: object = _UNSET,
) -> object:
    """Resolve a setting value by (domain, key) — the DYNAMIC path.

    Returns `object`, so a caller must narrow before use. That is deliberate:
    this function cannot know the type, and returning `Any` would have every
    call site silently unchecked rather than visibly needing a decision. When
    the setting IS known at the call site, use `resolve(db, spec)` and get its
    declared type instead.

    Resolution: tenant row -> platform row -> spec default.

    Precedence: a tenant-owned row (`tenant_id = tenant_id`) wins over the
    platform-default row (`tenant_id IS NULL`) wins over the spec's own
    `default`. The tenant lookup is skipped entirely when `tenant_id is None`
    (platform-level callers).

    Values are coerced to the spec's `value_type`. If coercion fails, or the
    coerced value violates `allowed` / `min_value` / `max_value`, resolution
    falls back to the spec default rather than raising — this mirrors
    `dotmac_sub`'s `resolve_value` behavior (a bad stored value degrades to
    the safe default instead of breaking every caller).

    If `key` isn't registered (e.g. the settings feature is disabled in this
    deployment), core consumers that must not hard-depend on the settings
    feature being enabled can pass an explicit `default=` kwarg, returned
    as-is. Without a `default=` kwarg, an unregistered key raises `KeyError`.

    No caching: see module docstring — a Redis-backed cache is phase 3.

    Thin delegator over `resolve_with_source` — see that function for the
    `source` ("tenant"/"platform"/"default") the settings admin API needs.
    """
    value, _source = resolve_with_source(
        db, domain, key, tenant_id=tenant_id, scope=scope, default=default
    )
    return value


def holds_since(
    db: Session, spec: SettingSpec[Any], *, tenant_id: UUID | None
) -> datetime | None:
    """Since when the value that holds for this organisation (``None``: the
    platform) has held: the newest history line that changed it, a changed
    default's line included. ``None``: nobody changed it that is known of.

    A save of the same value changes nothing, nor does removing a row whose
    value is what holds anyway. Where no line was ever written, the row's own
    day answers.
    """
    at_platform = SettingScope.platform()
    row = None
    places = [DomainSettingHistory.tenant_id.is_(None)]
    if tenant_id is not None:
        row = _select_row(db, spec.domain, spec.key, SettingScope.tenant(tenant_id))
        mine = DomainSettingHistory.tenant_id == tenant_id
        # an organisation's own value is not touched by the platform's lines
        places = [mine] if row is not None or not spec.inherits else [mine, *places]
    if row is None and (tenant_id is None or spec.inherits):
        row = _select_row(db, spec.domain, spec.key, at_platform)
    lines = db.scalars(
        select(DomainSettingHistory)
        .where(
            DomainSettingHistory.domain == spec.domain,
            DomainSettingHistory.key == spec.key,
            or_(*places),
        )
        .order_by(DomainSettingHistory.changed_at.desc())
    ).all()
    if not lines:
        return None if row is None else _utc(row.updated_at)
    holds = _history_text(spec, resolve(db, spec, tenant_id=tenant_id))
    for line in lines:
        if not line.secret_changed:
            if line.action == SettingChangeAction.delete:
                if holds is not None and line.value_after == holds:
                    continue
            elif line.value_before == line.value_after:
                continue
        return _utc(line.changed_at)
    return None


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _history_text(spec: SettingSpec[Any], value: object) -> str | None:
    """``value`` as a history line records it; None for a secret or no value."""
    if value is None or spec.is_secret:
        return None
    text, stored = _normalize_for_db(spec.value_type, value)
    return text if stored is None else json.dumps(stored)


def resolve_many(
    db: Session,
    domain: SettingDomain,
    keys: Sequence[str] | None = None,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
) -> dict[str, object]:
    """Resolve many settings of one domain at one scope, in one pass.

    Values are `object` for the same reason as `resolve_value`: the keys are
    chosen at runtime, so no single type describes them.

    `resolve_value` costs up to one query per level of the chain, so a screen
    reading twenty settings costs forty queries and the cache only helps once
    it is warm. This costs one query PER LEVEL regardless of how many keys are
    asked for — three or four, not eighty — by fetching each level's rows with
    `key IN (...)` and applying precedence in memory.

    `keys=None` means every registered key of the domain, which is what the
    settings screen actually wants.

    Precedence, coercion and the degrade-to-default rule come from `_finish`,
    the same function the single-key path uses. That sharing is deliberate: two
    implementations of these rules would drift, and a page reading in bulk would
    quietly disagree with the same settings read one at a time.
    """
    target = _scope_for(tenant_id, scope)
    wanted = (
        list(keys)
        if keys is not None
        else [spec.key for spec in all_specs() if spec.domain == domain]
    )
    specs = {}
    for key in wanted:
        try:
            specs[key] = get_spec(domain, key)
        except KeyError:
            continue
    if not specs:
        return {}

    # Serve whatever is already cached, and only query for the rest. Without
    # this the bulk path neither read nor warmed the cache, so the screen that
    # most needs it got no benefit AND left single-key reads still missing.
    resolved: dict[str, Any] = {}
    outstanding_specs: dict[str, SettingSpec] = {}
    for key, spec in specs.items():
        hit = _cached(domain, key, scope=target)
        if hit is not _CACHE_MISS:
            resolved[key] = cast("tuple[object, SettingSource]", hit)[0]
        else:
            outstanding_specs[key] = spec
    if not outstanding_specs:
        return resolved
    specs = outstanding_specs

    # Most specific first; the first level to supply a key wins it.
    #
    # A non-inheriting spec drops out of the walk after its own scope, so bulk
    # and single-key reads answer identically. Getting this wrong would be the
    # exact drift `_finish` is shared to prevent — a settings screen showing an
    # inherited GL account that no individual read would ever return.
    winner: dict[str, tuple[object | None, SettingSource]] = {}
    for depth, candidate in enumerate(resolution_chain(target, active_scope_kinds())):
        outstanding = [
            key
            for key, spec in specs.items()
            if key not in winner and (depth == 0 or spec.inherits)
        ]
        if not outstanding:
            break
        for row in _select_rows(db, domain, outstanding, candidate):
            winner[row.key] = (_extract_raw(row), candidate.kind)

    for key, spec in specs.items():
        raw, source = winner.get(key, (None, "default"))
        value, resolved_source = _finish(spec, raw, source)
        resolved[key] = value
        # Warm the cache from the bulk read too, so a later single-key read of
        # the same setting hits rather than repeating the work.
        _store_resolved(
            domain,
            key,
            scope=target,
            value=value,
            source=resolved_source,
            is_secret=spec.is_secret,
        )
    return resolved


def _select_rows(
    db: Session, domain: SettingDomain, keys: Sequence[str], scope: SettingScope
) -> Sequence[DomainSetting]:
    """Every active row for these keys at exactly this scope — one query."""
    statement = (
        select(DomainSetting)
        .where(DomainSetting.domain == domain)
        .where(DomainSetting.key.in_(list(keys)))
        .where(DomainSetting.scope_kind == scope.kind)
        .where(DomainSetting.is_active == True)  # noqa: E712
    )
    statement = statement.where(
        DomainSetting.tenant_id.is_(None)
        if scope.tenant_id is None
        else DomainSetting.tenant_id == scope.tenant_id
    )
    statement = statement.where(
        DomainSetting.scope_id.is_(None)
        if scope.scope_id is None
        else DomainSetting.scope_id == scope.scope_id
    )
    return db.scalars(statement).all()


def seed_settings_from_env(db: Session) -> int:
    """Create the platform row for any spec whose `env_var` is set and which has
    no row yet. Returns how many were created.

    This is what `env_var` means: a BOOTSTRAP input, read once, turned into a
    real row that then behaves like every other value — visible on the settings
    screen, editable, historied, and identical in every process.

    Idempotent and non-destructive: a setting that already has a platform row is
    left alone, so an operator who has since changed the value does not have it
    reverted on the next restart by a stale variable in the unit file. That
    one-way property is the reason this is safe to run on every boot.

    An empty variable is treated as unset — an exported-but-empty value is how a
    shell says "not configured", not how an operator says "the empty string".
    """
    created = 0
    for spec in all_specs():
        if not spec.env_var:
            continue
        raw = os.environ.get(spec.env_var)
        if raw is None or raw == "":
            continue
        platform = SettingScope.platform()
        if _select_row(db, spec.domain, spec.key, platform) is not None:
            continue
        try:
            ensure_by_key(
                db,
                spec.domain,
                spec.key,
                raw,
                scope=platform,
                changed_by=bootstrap_change_context(spec.env_var),
            )
        except (BadRequestError, ValueError) as exc:
            # A bad variable must not stop the boot, and must not be silent.
            logger.error(
                "Could not seed %s/%s from %s: %s",
                spec.domain.value,
                spec.key,
                spec.env_var,
                exc,
            )
            continue
        created += 1
    if created:
        logger.info("Seeded %d setting(s) from the environment", created)
    return created


def missing_required_settings(
    db: Session,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
) -> list[str]:
    """Required settings that resolve to nothing AT THIS SCOPE, as readable text.

    A spec is checked when its `required_at` names this scope's kind, so one
    call answers "is this tenant configured" without dragging in the
    deployment's own prerequisites or another tenant's.

    Returns a list rather than raising so the caller decides severity — fatal at
    boot for the deployment, a blocked provisioning step for a tenant, a warning
    on a settings screen. Reporting ALL of them at once matters: an operator
    bringing something up should see every missing value in one pass rather than
    rediscover them one restart at a time.
    """
    target = _scope_for(tenant_id, scope)
    errors: list[str] = []
    for spec in all_specs():
        if spec.required_at != target.kind:
            continue
        value, source = resolve_with_source(db, spec.domain, spec.key, scope=target)
        if value is None or (source == "default" and spec.default is None):
            errors.append(
                f"required setting {spec.domain.value}/{spec.key} is not "
                f"configured at scope {target.kind!r}: no row"
                + (f" (and {spec.env_var} was unset at boot)" if spec.env_var else "")
                + ", and no default"
            )
    return errors


def validate_required_settings(db: Session) -> list[str]:
    """The DEPLOYMENT's own prerequisites — every spec with
    `required_at="platform"`.

    Called once at startup by `create_app`, AFTER seeds run, because a seeded
    platform default is a real configured value. Finer scopes are deliberately
    not checked here: a tenant that does not exist yet cannot be missing
    anything, and enumerating every tenant at boot would make startup cost grow
    with the customer count. Use `missing_required_settings` at the moment a
    given scope matters.
    """
    return missing_required_settings(db, scope=SettingScope.platform())


def validate_spec_value(spec: SettingSpec[Any], value: object) -> object:
    """Validate `value` against `spec`'s type/allowed/range constraints for a WRITE.

    Unlike `resolve_value`'s coercion (which silently degrades an unreadable
    *stored* value to the spec default — a read-path safety net), this is the
    write-path gate: any violation raises `BadRequestError` instead of
    guessing, so the caller (the settings admin API) can return a clean 400
    before anything is written. Returns the coerced value, ready to pass to
    `upsert_by_key`.

    `None` is never accepted, for any `value_type`. This closes a gap in
    `_normalize_for_db`: passed straight through, `None` would either violate
    the `ck_domain_settings_value_alignment` CHECK constraint at flush time
    for `json` (raising a raw `IntegrityError` instead of a clean 400) or
    silently store `false` for `boolean` (a null update would be
    misinterpreted as an explicit "off" with no error at all).

    A spec's `validator`, if set, runs last and raises `BadRequestError` too
    (wrapping its `ValueError`) — e.g. the `display` domain's IANA-timezone
    and strftime-format checks.
    """
    if value is None:
        raise BadRequestError(f"{spec.domain.value}/{spec.key}: value must not be null")

    # Validated through the WRITE direction (`to_storage`), not the read one.
    # `_coerce` answers "can this STORED form be read back", which is a
    # different question: a `money` value arrives here as a `Money` object and
    # is stored as a dict, so read-direction coercion rejected every valid write.
    # The two directions are a matched pair on one spec precisely so each is
    # used for its own half.
    # Round-tripped through the type's OWN matched pair: `to_storage` rejects an
    # invalid value, and `from_storage` of the result is the canonical Python
    # form — so a form's "30" becomes 30 and a `Money` stays a `Money`.
    #
    # Validating with `from_storage` alone (as this did) asks the wrong
    # question — "can this STORED form be read back" — and rejected every valid
    # `money` write, since one arrives as a `Money` and is stored as a dict.
    # Validating with `to_storage` alone skips the coercion the form boundary
    # depends on, so "abc" for an integer sailed through.
    try:
        type_spec = active_setting_value_types().require(spec.value_type)
        coerced = type_spec.from_storage(type_spec.to_storage(value))
    except UndeclaredValueTypeError as exc:
        raise BadRequestError(f"{spec.domain.value}/{spec.key}: {exc}") from None
    except ValueError as exc:
        raise BadRequestError(
            f"{spec.domain.value}/{spec.key}: invalid value for type "
            f"{spec.value_type.value} ({exc})"
        ) from None
    if coerced is None:
        raise BadRequestError(
            f"{spec.domain.value}/{spec.key}: invalid value for type "
            f"{spec.value_type.value}"
        )

    if spec.allowed is not None and coerced not in spec.allowed:
        raise BadRequestError(
            f"{spec.domain.value}/{spec.key}: value must be one of "
            f"{sorted(spec.allowed)}"
        )

    if isinstance(coerced, int) and not isinstance(coerced, bool):
        if spec.min_value is not None and coerced < spec.min_value:
            raise BadRequestError(
                f"{spec.domain.value}/{spec.key}: value must be >= {spec.min_value}"
            )
        if spec.max_value is not None and coerced > spec.max_value:
            raise BadRequestError(
                f"{spec.domain.value}/{spec.key}: value must be <= {spec.max_value}"
            )

    if spec.validator is not None:
        try:
            spec.validator(coerced)
        except ValueError as exc:
            raise BadRequestError(
                f"Invalid value for {spec.domain.value}.{spec.key}: {exc}"
            ) from None

    return coerced


def _normalize_for_db(
    value_type: SettingValueType,
    value: object,
    *,
    is_secret: bool = False,
    place: SettingPlace | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Split a Python value into the model's (value_text, value_json) pair.

    Which column a type uses, and how it renders, both come from its
    `ValueTypeSpec` — so a new type needs no edit here. `to_storage` raises
    `ValueError` on an invalid value, which the write path surfaces as a clean
    400 rather than an `IntegrityError` at flush time.

    A secret is encrypted at this last point before the value reaches the
    column, so both writers get it from one place. Only `text`-stored types can
    be secret: encrypting a JSON structure would need per-field handling that
    does not exist, and silently storing it in the clear would be worse.
    """
    spec = active_setting_value_types().require(value_type)
    stored = spec.to_storage(value)
    if spec.storage == "json":
        if is_secret:
            raise ValueError(
                f"value type {str(value_type)!r} stores JSON and cannot be a "
                "secret — a secret must be a scalar this can encrypt whole"
            )
        return None, cast("dict[str, Any]", stored)
    text = str(stored)
    if not is_secret:
        return text, None
    if looks_encrypted(text):
        raise BadRequestError("Type the secret itself, not its stored text")
    return encrypt_value(text, place=place), None


def _stored_text(row: DomainSetting) -> str | None:
    """The row's current value as history records it — text or dumped JSON."""
    if row.value_json is not None:
        return json.dumps(row.value_json)
    return row.value_text


SETTING_CHANGED_EVENT = "settings.changed"


def _emit_change(
    db: Session, *, spec: SettingSpec[Any], key: str, scope: SettingScope, action: str
) -> None:
    """Announce a setting change on the outbox, in the caller's transaction.

    A setting change is invisible to anything holding derived state — another
    worker's cache, a projection, a process that read the value at boot. The
    kernel already has an outbox for exactly this, and settings simply were not
    using it.

    **The value is never in the payload.** A subscriber that needs it resolves
    it, which keeps one reader of the value and means a secret does not travel
    through a delivery pipeline with its own retention and logging.

    Off unless `SETTINGS_CHANGE_EVENTS` is set: an event with no relay running
    is a row that accumulates forever. Failure to enqueue is swallowed and
    logged — a notification that could not be sent must not roll back the write
    it was describing.
    """
    if not settings.settings_change_events:
        return
    # Imported HERE, not at module scope: the outbox reaches the database layer,
    # and `import dotmac_kernel.settings_resolver` must keep working without a
    # DATABASE_URL — that is a documented property of the supported surface and
    # the `kernel-floors` job proves it by importing with the variable unset.
    from dotmac_kernel.messaging.outbox import enqueue_event, enqueue_platform_event

    payload: dict[str, object] = {
        "domain": str(spec.domain),
        "key": key,
        "action": action,
        "scope_kind": scope.kind,
        "scope_id": str(scope.scope_id) if scope.scope_id else None,
        "is_secret": spec.is_secret,
    }
    try:
        if scope.tenant_id is None:
            enqueue_platform_event(
                db, event_type=SETTING_CHANGED_EVENT, payload=payload
            )
        else:
            enqueue_event(
                db,
                tenant_id=scope.tenant_id,
                event_type=SETTING_CHANGED_EVENT,
                payload=payload,
            )
    except Exception as exc:  # never fail the write for a notification
        logger.warning("Settings change event not enqueued for %s: %s", key, exc)


def _record_history(
    db: Session,
    *,
    row: DomainSetting,
    spec: SettingSpec[Any],
    action: SettingChangeAction,
    before: str | None,
    changed_by: SettingChangeContext | None = None,
) -> DomainSettingHistory | None:
    """Record one value transition. Called by both writers, never by a caller.

    A secret's value is redacted rather than stored — see
    `DomainSettingHistory`'s docstring for why a history table must not become
    the place a rotated credential outlives its rotation. WHO made the change is
    recorded, because it is intrinsic to the change record; without it an
    operator answering "who turned this off" would be joining tables on
    timestamp proximity.
    """
    if str(row.domain) == str(PERSONAL_DOMAIN):
        # A person's own choices are not a tenant change record: the history rows
        # carry only a tenant and are read across settings by tenant admins.
        return None
    entry = DomainSettingHistory(
        tenant_id=row.tenant_id,
        domain=row.domain,
        key=row.key,
        setting_id=row.id,
        action=action,
        value_before=None if spec.is_secret else before,
        value_after=None if spec.is_secret else _stored_text(row),
        secret_changed=spec.is_secret,
        changed_by_party_id=changed_by.actor_party_id if changed_by else None,
        change_reason=changed_by.reason if changed_by else None,
        ip_address=changed_by.ip_address if changed_by else None,
        user_agent=changed_by.user_agent if changed_by else None,
        request_id=changed_by.request_id if changed_by else None,
    )
    if changed_by is not None and changed_by.changed_at is not None:
        entry.changed_at = changed_by.changed_at
    db.add(entry)
    db.flush()
    return entry


def upsert_by_key(
    db: Session,
    domain: SettingDomain,
    key: str,
    value: object,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
    changed_by: SettingChangeContext | None = None,
) -> DomainSetting:
    """Create or overwrite the (domain, key, tenant_id) row with `value`.

    `tenant_id=None` writes the PLATFORM row — only callers holding a
    platform-role session (`dotmac_kernel.db.PlatformSessionLocal` /
    `get_platform_db`, i.e. the `platform_api` DB role) may pass `None`;
    `app_user` cannot write NULL-tenant rows (enforced by the settings
    migration's RLS policy), so a tenant-scoped session attempting this fails
    at the DB layer, not here.
    """
    domain = active_setting_domains().require(domain)
    target = _scope_for(tenant_id, scope)
    _require_matching_scope(domain, target)
    active_scope_kinds().require(target.kind)
    spec = get_spec(domain, key)
    # Enforced HERE, not only in whichever service remembered to call it. The
    # writer already refuses an undeclared domain, an undeclared scope kind and
    # an uncoercible value; leaving `allowed`/min/max/`validator` to the caller
    # meant an out-of-range write succeeded and the READ then degraded it to the
    # default — so the operator saw no error and the setting silently did not
    # take effect. Returns the coerced value, which is what gets stored.
    value = validate_spec_value(spec, value)
    if spec.write_check is not None:
        try:
            spec.write_check(db, target.tenant_id, value)
        except ValueError as exc:
            raise BadRequestError(
                f"Invalid value for {spec.domain.value}.{spec.key}: {exc}"
            ) from None
    value_text, value_json = _normalize_for_db(
        spec.value_type,
        value,
        is_secret=spec.is_secret,
        place=SettingPlace(target.tenant_id, target.kind, target.scope_id, domain, key),
    )

    row = _select_row(db, domain, key, target)
    if row is not None:
        # Captured BEFORE the assignment: once the attribute is set, the prior
        # value is only recoverable from the session's history, which a later
        # flush discards.
        before = _stored_text(row)
        row.value_type = spec.value_type
        row.value_text = value_text
        row.value_json = value_json
        # The database hides a row from a read-only login by this mark, so a
        # spec that became secret must reach a row written before it did.
        row.is_secret = spec.is_secret
        db.flush()
        _record_history(
            db,
            row=row,
            spec=spec,
            action=SettingChangeAction.update,
            before=before,
            changed_by=changed_by,
        )
        _invalidate_cache(domain, key, scope=target)
        _emit_change(db, spec=spec, key=key, scope=target, action="update")
        return row

    row = DomainSetting(
        tenant_id=target.tenant_id,
        scope_kind=target.kind,
        scope_id=target.scope_id,
        domain=domain,
        key=key,
        value_type=spec.value_type,
        value_text=value_text,
        value_json=value_json,
        is_secret=spec.is_secret,
    )
    db.add(row)
    db.flush()
    # A creating line by no one, without a reason, is the sign of a default the
    # start once stored, which it removes (D-1667). A save is never that.
    told = changed_by or SettingChangeContext()
    if not (told.actor_party_id or told.reason or told.request_id):
        told = replace(told, reason=UNNAMED_SAVE)
    _record_history(
        db,
        row=row,
        spec=spec,
        action=SettingChangeAction.create,
        before=None,
        changed_by=told,
    )
    _invalidate_cache(domain, key, scope=target)
    _emit_change(db, spec=spec, key=key, scope=target, action="create")
    return row


def write_owned(
    db: Session,
    spec: SettingSpec[T],
    value: object,
    *,
    command: str,
    scope: SettingScope,
    changed_by: SettingChangeContext,
    reason: str,
) -> DomainSetting:
    """The write of a setting that only its own command may change.

    Refuses unless `spec` is the registered one, `command` is its `owned_by`,
    and both the person and the reason are given. Then `upsert_by_key`: the
    same check, history row and change event.
    """
    registered = get_spec(spec.domain, spec.key)
    name = f"{spec.domain.value}.{spec.key}"
    if _fingerprint(registered) != _fingerprint(spec):
        raise ValueError(f"{name} is not the registered setting")
    if not command or registered.owned_by != command:
        raise ValueError(f"{name} is not written by the command {command!r}")
    if changed_by.actor_party_id is None or not reason.strip():
        raise ValueError(f"a change of {name} needs a person and a reason")
    return upsert_by_key(
        db,
        spec.domain,
        spec.key,
        value,
        scope=scope,
        changed_by=replace(changed_by, reason=reason),
    )


def _value_without(db: Session, spec: SettingSpec[Any], target: SettingScope) -> object:
    """What a read at ``target`` will give once that scope's own row is gone."""
    chain = (
        resolution_chain(target, active_scope_kinds()) if spec.inherits else (target,)
    )
    for candidate in chain:
        if candidate == target:
            continue
        row = _select_row(db, spec.domain, spec.key, candidate)
        if row is not None:
            return _finish(spec, _extract_raw(row), candidate.kind)[0]
    return _finish(spec, None, "default")[0]


def clear_by_key(
    db: Session,
    domain: SettingDomain,
    key: str,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
    changed_by: SettingChangeContext | None = None,
) -> bool:
    """Remove the override at exactly this scope. Returns whether one existed.

    Setting a value had no inverse: a tenant could override a platform default
    but never go back to inheriting it, which is the kind of hole that ends with
    someone running DELETE by hand in production.

    DELETES the row rather than deactivating it. `is_active=False` would leave a
    tombstone that the uniqueness index still counts, so the scope could never
    be set again — and "inherit from above" is precisely the absence of a row,
    not a row that says nothing.

    Only this scope's own row goes. A tenant clearing its override does not
    touch the platform value it falls back to, and clearing something that was
    never set is a no-op rather than an error.
    """
    domain = active_setting_domains().require(domain)
    target = _scope_for(tenant_id, scope)
    _require_matching_scope(domain, target)
    active_scope_kinds().require(target.kind)
    spec = get_spec(domain, key)

    row = _select_row(db, domain, key, target)
    if row is None:
        return False

    # Clearing is a save of what then holds: asked before the row goes.
    if spec.write_check is not None:
        try:
            spec.write_check(db, target.tenant_id, _value_without(db, spec, target))
        except ValueError as exc:
            raise BadRequestError(
                f"Invalid value for {spec.domain.value}.{spec.key}: {exc}"
            ) from None

    before = _stored_text(row)
    _record_history(
        db,
        row=row,
        spec=spec,
        action=SettingChangeAction.delete,
        before=before,
        changed_by=changed_by,
    )
    db.delete(row)
    db.flush()
    _invalidate_cache(domain, key, scope=target)
    _emit_change(db, spec=spec, key=key, scope=target, action="delete")
    return True


def ensure_by_key(
    db: Session,
    domain: SettingDomain,
    key: str,
    value: object,
    *,
    tenant_id: UUID | None | object = _UNSET,
    scope: SettingScope | None = None,
    changed_by: SettingChangeContext | None = None,
) -> DomainSetting:
    """Insert the (domain, key, tenant_id) row with `value` if missing; else no-op.

    Idempotent and never overwrites an existing (e.g. operator-set) row —
    unlike `upsert_by_key`, a second call with a different `value` is a no-op.
    Used by `seed_settings_from_env`, so a later boot never clobbers an
    admin's changes.

    Race-safe: if two callers race to insert the same row (e.g. two app
    instances seeding concurrently on startup), the partial unique index
    (`uq_domain_settings_platform` / `uq_domain_settings_tenant`) makes the
    loser's INSERT raise `IntegrityError`. That path rolls back and re-selects
    the winner's row instead of propagating the error — ported from
    `dotmac_sub:app/services/domain_settings.py::ensure_by_key`.

    WARNING — the bare `db.rollback()` on the race path above is safe ONLY
    because this function is called exclusively from a dedicated PLATFORM
    session (`seed_settings_from_env` at startup, outside any request),
    which owns its whole transaction and sets no per-request state on it.
    NEVER call `ensure_by_key` from a request-scoped `get_db` session — a
    full rollback there would discard that session's `SET LOCAL
    app.current_tenant` RLS context along with the race-loser's failed
    INSERT, reintroducing finding F3 (see `dotmac_kernel.db.conflict_savepoint`
    and this repo's CLAUDE.md "Hard rules" entry on feature-service
    rollbacks) for any query run afterwards on the same session. If a
    request-scoped caller ever needs "insert if missing" semantics, wrap the
    insert in `conflict_savepoint` instead of reusing this function's
    `db.rollback()`.

    `tenant_id=None` targets the PLATFORM row — only a platform-role session
    should pass `None` (see `upsert_by_key`'s docstring).
    """
    domain = active_setting_domains().require(domain)
    target = _scope_for(tenant_id, scope)
    _require_matching_scope(domain, target)
    active_scope_kinds().require(target.kind)
    existing = _select_row(db, domain, key, target)
    if existing is not None:
        return existing

    spec = get_spec(domain, key)
    # Same enforcement as `upsert_by_key`: a seed that plants a value the spec
    # forbids should fail at boot, not resolve to the default forever after.
    value = validate_spec_value(spec, value)
    if spec.write_check is not None:
        try:
            spec.write_check(db, target.tenant_id, value)
        except ValueError as exc:
            raise BadRequestError(
                f"Invalid value for {spec.domain.value}.{spec.key}: {exc}"
            ) from None
    value_text, value_json = _normalize_for_db(
        spec.value_type,
        value,
        is_secret=spec.is_secret,
        place=SettingPlace(target.tenant_id, target.kind, target.scope_id, domain, key),
    )
    row = DomainSetting(
        tenant_id=target.tenant_id,
        scope_kind=target.kind,
        scope_id=target.scope_id,
        domain=domain,
        key=key,
        value_type=spec.value_type,
        value_text=value_text,
        value_json=value_json,
        is_secret=spec.is_secret,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raced = _select_row(db, domain, key, target)
        if raced is not None:
            # The race LOSER wrote nothing, so it records nothing: the winner
            # already recorded the one creation that happened.
            return raced
        raise
    _record_history(
        db,
        row=row,
        spec=spec,
        action=SettingChangeAction.create,
        before=None,
        changed_by=changed_by,
    )
    _invalidate_cache(domain, key, scope=target)
    _emit_change(db, spec=spec, key=key, scope=target, action="create")
    return row


__all__ = [
    "BOOTSTRAP_PROVENANCE",
    "SETTING_CHANGED_EVENT",
    "SettingChangeContext",
    "SettingSpec",
    "StoredSetting",
    "StrictSettingResolutionError",
    "StrictSettingResolutionReason",
    "active_setting_defaults",
    "bootstrap_change_context",
    "holds_since",
    "clear_by_key",
    "install_setting_defaults",
    "missing_required_settings",
    "register_specs",
    "resolve",
    "resolve_many",
    "resolve_strict",
    "resolve_value",
    "seed_settings_from_env",
    "stored_at",
    "upsert_by_key",
    "validate_required_settings",
    "write_owned",
]
