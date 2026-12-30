"""Settings administration: one generic, stateless write path.

Everything an operator can do to a setting goes through `write_setting` (set),
`restore_setting` (a NEW write that re-applies a recorded earlier value),
`apply_import` (many writes) or `approve_proposal` (a deferred write). Each one:

- refuses an undeclared domain or key (the registries are the authority, never
  the request);
- requires an actor and a non-blank reason, and records both on the setting's
  history row (`SettingChangeContext`) and on an audit event;
- validates through the kernel's `validate_spec_value` before anything is stored;
- NEVER puts a value in an audit event, a log line, an export or a history row
  when the spec is secret (the kernel's history writer redacts; this module only
  ever reports a secret as set or unset).

The module is STATELESS: it owns no table. Its data is the kernel's
`domain_settings` / `domain_setting_history` rows and audit events. The optional
maker-checker (default OFF) keeps its pending proposals in one declared JSON
setting (`settings_admin/pending_changes`) so that, too, needs no schema.

Nothing here commits: the caller owns the transaction (a request-scoped session).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import settings_crypto
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.record_versions import require_same
from dotmac_kernel.setting_domains import (
    UndeclaredSettingDomainError,
    active_setting_domains,
)
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import active_setting_value_types
from dotmac_kernel.settings_admin import (
    all_specs,
    get_spec,
    resolve_with_source,
    upsert_by_key,
    validate_spec_value,
)
from dotmac_kernel.settings_models import (
    DomainSettingHistory,
    SettingChangeAction,
    SettingDomain,
)
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    clear_by_key,
    stored_at,
)
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from dotmac_settings_admin.access import (
    Access,
    require_decide,
    require_manage,
    require_read,
)
from dotmac_settings_admin.audit_seam import require_audit_writer
from dotmac_settings_admin.specs import ADMIN_DOMAIN, INTERNAL_KEYS

MAX_REASON_LENGTH = 500
AUDIT_UPDATE = "settings_admin.setting.update"
AUDIT_CLEAR = "settings_admin.setting.clear"
AUDIT_RESTORE = "settings_admin.setting.restore"
AUDIT_IMPORT = "settings_admin.import.apply"
AUDIT_PROPOSE = "settings_admin.proposal.create"
AUDIT_APPROVE = "settings_admin.proposal.approve"
AUDIT_REJECT = "settings_admin.proposal.reject"
AUDIT_ACTIONS = (
    AUDIT_UPDATE,
    AUDIT_CLEAR,
    AUDIT_RESTORE,
    AUDIT_IMPORT,
    AUDIT_PROPOSE,
    AUDIT_APPROVE,
    AUDIT_REJECT,
)

#: Fixed display mask used where a UI needs a placeholder; never a credential.
SET_LABEL = "set"
UNSET_LABEL = "unset"


@dataclass(frozen=True, slots=True)
class Actor:
    """Who is acting, and on which request. `party_id` is mandatory."""

    party_id: UUID
    ip_address: str | None = None
    user_agent: str | None = None
    request_id: str | None = None
    #: One moment shared by every setting one page save writes.
    changed_at: datetime | None = None
    #: What this person may read and manage, setting by setting. ``None`` is a
    #: system actor (a seed, a command line): not restricted per field.
    access: Access | None = None

    def change_context(self, reason: str) -> SettingChangeContext:
        return SettingChangeContext(
            changed_at=self.changed_at,
            actor_party_id=self.party_id,
            reason=reason,
            ip_address=self.ip_address,
            user_agent=(self.user_agent or None) and self.user_agent[:500],
            request_id=self.request_id,
        )


@dataclass(frozen=True, slots=True)
class SettingView:
    """One declared setting as an editor shows it. A secret has NO value here."""

    domain: str
    key: str
    value: object | None
    value_type: str
    label: str | None
    description: str | None
    is_secret: bool
    is_set: bool
    source: str
    has_override: bool
    owner: str | None
    unreadable: bool = False
    #: how many changes this setting has had; a write by machine names it
    etag: str = "0"


@dataclass(frozen=True, slots=True)
class DomainSummary:
    domain: str
    owner: str | None
    count: int


@dataclass(frozen=True, slots=True)
class WriteOutcome:
    """`applied` is False only when maker-checker turned the write into a proposal."""

    setting: SettingView
    applied: bool
    proposal_id: str | None = None


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    id: UUID
    action: str
    changed_at: datetime
    changed_by_party_id: UUID | None
    reason: str | None
    value_before: str | None
    value_after: str | None
    secret_changed: bool
    restorable: bool


# ── Validation helpers ──────────────────────────────────────────────────────


def clean_reason(reason: object) -> str:
    text = str(reason or "").strip()
    if not text:
        raise BadRequestError("A reason is required for every settings change.")
    if len(text) > MAX_REASON_LENGTH:
        raise BadRequestError(
            f"The reason must be at most {MAX_REASON_LENGTH} characters."
        )
    return text


def _require_actor(actor: Actor | None) -> Actor:
    if actor is None or actor.party_id is None:
        raise BadRequestError("An actor is required for every settings change.")
    require_audit_writer()  # fail closed before anything is stored
    return actor


def declared_domain(domain: str) -> SettingDomain:
    """The registered domain, or 404. The registry makes a string a real domain."""
    try:
        return active_setting_domains().require(domain)
    except UndeclaredSettingDomainError:
        raise NotFoundError(f"Unknown settings domain: {domain}") from None


def command_owned_place(domain: str, key: str) -> str | None:
    """Where a command-owned setting is changed, from the spec's own declaration
    (``owned_by`` / ``change_in``); ``None`` when the generic editor may write it."""
    try:
        spec = get_spec(declared_domain(domain), key)
    except Exception:
        return None
    if spec.owned_by is None:
        return None
    # `owned_by` alone refuses; the place defaults to the owning command's name.
    return spec.change_in or spec.owned_by


def refuse_command_owned(spec: SettingSpec[Any]) -> None:
    place = command_owned_place(str(spec.domain), spec.key)
    if place is not None:
        raise ForbiddenError(f"This setting is changed only in {place}.")


def _refuse_unwritable(db: Session, tenant_id: UUID, spec: SettingSpec[Any]) -> None:
    """The one check every write runs: command-owned first, then read-only/condition."""
    refuse_command_owned(spec)
    from dotmac_settings_admin.workspace import refuse_unwritable

    refuse_unwritable(db, tenant_id, spec)


def declared_spec(domain: str, key: str) -> SettingSpec[Any]:
    """The declared spec for an editable setting; undeclared/internal is refused."""
    domain_enum = declared_domain(domain)
    if str(domain_enum) == "personal" or (str(domain_enum), key) in INTERNAL_KEYS:
        raise NotFoundError(f"Unknown setting: {domain}/{key}")
    try:
        return get_spec(domain_enum, key)
    except KeyError:
        raise NotFoundError(f"Unknown setting: {domain}/{key}") from None


def _is_no_secret(value: str) -> bool:
    text = value.strip()
    if text.startswith(settings_crypto.SEALED_PREFIX) or text == "***MASKED***":
        return True
    return len(text) >= 3 and set(text) <= set("*•●·")


def _guard_value(spec: SettingSpec[Any], value: object) -> object:
    """Write-time rules that are not part of the spec's read-path validator."""
    if spec.is_secret and isinstance(value, str) and _is_no_secret(value):
        # A mask or a sealed value read somewhere and sent back would replace
        # the real one.
        raise BadRequestError(f"Invalid value for {spec.domain}/{spec.key}.")
    try:
        return validate_spec_value(spec, value)
    except BadRequestError:
        if spec.is_secret:
            # Validator text may embed the typed input; a secret is never echoed.
            raise BadRequestError(
                f"Invalid value for {spec.domain}/{spec.key}."
            ) from None
        raise


# ── Reading ─────────────────────────────────────────────────────────────────


def _view(db: Session, tenant_id: UUID, spec: SettingSpec[Any]) -> SettingView:
    from dotmac_settings_admin.workspace import safe_resolve, safe_stored

    value, source, unreadable = safe_resolve(db, spec, tenant_id)
    override, opaque = safe_stored(db, spec, tenant_id)
    unreadable = unreadable or opaque
    if spec.is_secret and override is not None and not unreadable:
        from dotmac_settings_admin.workspace import secret_readable

        unreadable = not secret_readable(db, spec, tenant_id)
    return SettingView(
        domain=str(spec.domain),
        key=spec.key,
        value=None if spec.is_secret else value,
        value_type=str(spec.value_type),
        label=spec.label,
        description=spec.description,
        is_secret=spec.is_secret,
        is_set=(source != "default") if spec.is_secret else True,
        unreadable=unreadable,
        source=source,
        has_override=override is not None,
        owner=active_setting_domains().owner(str(spec.domain)),
    )


def setting_version(db: Session, tenant_id: UUID, domain: str, key: str) -> str:
    """The history is append-only, so its length is the version."""
    return str(
        db.scalar(
            select(func.count())
            .select_from(DomainSettingHistory)
            .where(
                DomainSettingHistory.tenant_id == tenant_id,
                DomainSettingHistory.domain == domain,
                DomainSettingHistory.key == key,
            )
        )
    )


def require_setting_seen(
    db: Session, tenant_id: UUID, domain: str, key: str, given: str
) -> None:
    """Under the page's lock, so nothing is written between this and the write."""
    spec = declared_spec(domain, key)
    lock_page_of(db, tenant_id, str(spec.domain), spec.key)
    require_same(setting_version(db, tenant_id, str(spec.domain), spec.key), given)


def setting_of_history(
    db: Session, tenant_id: UUID, history_id: UUID
) -> tuple[str, str]:
    row = db.scalar(
        select(DomainSettingHistory).where(
            DomainSettingHistory.id == history_id,
            DomainSettingHistory.tenant_id == tenant_id,
        )
    )
    if row is None:
        raise NotFoundError("Unknown history entry.")
    return str(row.domain), row.key


def _editable_specs(domain: str | None = None) -> list[SettingSpec[Any]]:
    specs = [
        s
        for s in all_specs()
        if (str(s.domain), s.key) not in INTERNAL_KEYS
        and active_setting_domains().is_declared(str(s.domain))
    ]
    if domain is not None:
        specs = [s for s in specs if str(s.domain) == str(domain)]
    return sorted(specs, key=lambda s: (str(s.domain), s.key))


def list_domains(db: Session) -> list[DomainSummary]:
    """Every declared domain that has editable specs, with its owning module."""
    counts: dict[str, int] = {}
    for spec in _editable_specs():
        counts[str(spec.domain)] = counts.get(str(spec.domain), 0) + 1
    registry = active_setting_domains()
    return sorted(
        (DomainSummary(d, registry.owner(d), n) for d, n in counts.items()),
        key=lambda s: (s.owner or "", s.domain),
    )


def list_settings(
    db: Session, tenant_id: UUID, domain: str, access: Access | None = None
) -> list[SettingView]:
    declared_domain(domain)
    counted = db.execute(
        select(DomainSettingHistory.key, func.count())
        .where(
            DomainSettingHistory.tenant_id == tenant_id,
            DomainSettingHistory.domain == domain,
        )
        .group_by(DomainSettingHistory.key)
    )
    versions = {key: str(number) for key, number in counted}
    return [
        replace(_view(db, tenant_id, s), etag=versions.get(s.key, "0"))
        for s in _editable_specs(domain)
        if access is None or access.may_read(str(s.domain), s.key)
    ]


def get_setting(
    db: Session,
    tenant_id: UUID,
    domain: str,
    key: str,
    access: Access | None = None,
) -> SettingView:
    spec = declared_spec(domain, key)
    require_read(access, str(spec.domain), spec.key)
    return _view(db, tenant_id, spec)


# ── Audit ───────────────────────────────────────────────────────────────────


def _audit(
    db: Session,
    tenant_id: UUID,
    actor: Actor,
    *,
    action: str,
    entity_id: str,
    reason: str,
    details: dict[str, object],
) -> None:
    # The value is NEVER in `details`: the history row holds it (redacted for a
    # secret), and an audit trail must not become a second copy of a credential.
    require_audit_writer()(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor.party_id,
        actor_type="user",
        actor_id=str(actor.party_id),
        action=action,
        entity_type="setting",
        entity_id=entity_id,
        request_id=actor.request_id,
        ip_address=actor.ip_address,
        user_agent=actor.user_agent,
        details={**details, "reason": reason},
    )


# ── Organisation profile ────────────────────────────────────────────────────

_ORGANISATION_KEYS = (
    "legal_name",
    "trading_name",
    "registered_address",
    "country_code",
    "contact_email",
    "contact_phone",
)


def organisation_profile(db: Session, tenant_id: UUID) -> dict[str, str]:
    """The tenant's organisation profile, for any caller (documents, e-mail footers)."""
    return {
        key: str(
            resolve_with_source(
                db, SettingDomain("organisation"), key, tenant_id=tenant_id
            )[0]
            or ""
        )
        for key in _ORGANISATION_KEYS
    }


# ── Maker-checker (optional, default OFF) ───────────────────────────────────


def maker_checker_enabled(db: Session, tenant_id: UUID) -> bool:
    value, _ = resolve_with_source(
        db, ADMIN_DOMAIN, "maker_checker", tenant_id=tenant_id
    )
    return value is True


def lock_page_of(db: Session, tenant_id: UUID, area: str, key: str) -> None:
    """Every write road takes the page's lock first (the same one a page save
    takes), then the pending lock: always in this order, so a page that is open
    cannot silently overwrite an API write, an import or an approval, and no two
    roads can wait on each other. A setting on no page has no page to lock."""
    from dotmac_settings_admin import workspace

    if area == "wording" and key.endswith(".words"):
        # a module's words are edited on the Words page: its lock is theirs
        workspace.lock_page(db, tenant_id, f"words.{key.removesuffix('.words')}")
        return
    registry = workspace._REGISTRY.get()
    page = registry.page_of(area, key) if registry is not None else None
    if page is not None:
        workspace.lock_page(db, tenant_id, page.code)


def _lock_pending(db: Session, tenant_id: UUID) -> None:
    """Serialise proposal read-modify-write per tenant (transaction-scoped).

    `pending_changes` is one JSON row; without a lock two concurrent writers
    each read a stale list and the last commit silently drops or resurrects a
    proposal. A no-op off PostgreSQL (the unit lane is single-session SQLite).
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"settings_admin.pending:{tenant_id}"},
    )


def _pending(db: Session, tenant_id: UUID) -> dict[str, dict[str, Any]]:
    # Read the stored row, not the resolver cache: after taking the lock the
    # list must reflect what other transactions have already committed.
    stored = stored_at(
        db, ADMIN_DOMAIN, "pending_changes", scope=SettingScope.tenant(tenant_id)
    )
    value = stored.raw if stored is not None and stored.valid else None
    items = value.get("items", {}) if isinstance(value, dict) else {}
    return {str(k): dict(v) for k, v in items.items()}


def _store_pending(
    db: Session,
    tenant_id: UUID,
    items: dict[str, dict[str, Any]],
    actor: Actor,
    reason: str,
) -> None:
    upsert_by_key(
        db,
        ADMIN_DOMAIN,
        "pending_changes",
        {"items": items},
        tenant_id=tenant_id,
        changed_by=actor.change_context(reason),
    )


def list_proposals(
    db: Session, tenant_id: UUID, access: Access | None = None
) -> list[dict[str, Any]]:
    """Pending proposals with the proposed and current value side by side: those
    of a setting the person may read or may decide on.

    Values appear only for a non-secret spec; a proposal for a spec that is
    secret now (or no longer declared) shows no value at all.
    """
    rows: list[dict[str, Any]] = []
    for pid, item in _pending(db, tenant_id).items():
        if access is not None and not (
            access.may_read(item["domain"], item["key"])
            or access.may_decide(item["domain"], item["key"])
        ):
            continue
        entry: dict[str, Any] = {"id": pid, **item, "current": None}
        try:
            spec = declared_spec(item["domain"], item["key"])
        except NotFoundError:
            entry["value"] = entry["was"] = None
            rows.append(entry)
            continue
        if spec.is_secret:
            entry["value"] = entry["was"] = None
        else:
            entry["current"] = _view(db, tenant_id, spec).value
        rows.append(entry)
    return sorted(rows, key=lambda p: p.get("proposed_at", ""))


# ── Writing ─────────────────────────────────────────────────────────────────


def _apply(
    db: Session,
    tenant_id: UUID,
    actor: Actor,
    spec: SettingSpec[Any],
    value: object,
    reason: str,
    *,
    action: str,
    extra: dict[str, object] | None = None,
    require: Callable[[Access | None, str, str], None] = require_manage,
) -> None:
    lock_page_of(db, tenant_id, str(spec.domain), spec.key)
    require(actor.access, str(spec.domain), spec.key)  # at THIS moment
    coerced = _guard_value(spec, value)
    _refuse_unwritable(db, tenant_id, spec)
    upsert_by_key(
        db,
        spec.domain,
        spec.key,
        coerced,
        tenant_id=tenant_id,
        changed_by=actor.change_context(reason),
    )
    _audit(
        db,
        tenant_id,
        actor,
        action=action,
        entity_id=spec.key,
        reason=reason,
        details={
            "domain": str(spec.domain),
            "key": spec.key,
            "is_secret": spec.is_secret,
            **(extra or {}),
        },
    )


def write_setting(
    db: Session,
    tenant_id: UUID,
    *,
    actor: Actor | None,
    domain: str,
    key: str,
    value: object,
    reason: object,
    may_approve: bool,
) -> WriteOutcome:
    """Set one tenant override. Actor and reason are mandatory; audited in-transaction.

    `may_approve` says whether the actor holds the approve permission. It matters
    only when the tenant has turned the optional maker-checker ON: a writer
    without it can then only propose.
    """
    actor = _require_actor(actor)
    reason_text = clean_reason(reason)
    spec = declared_spec(domain, key)
    require_manage(actor.access, str(spec.domain), spec.key)
    lock_page_of(db, tenant_id, str(spec.domain), spec.key)
    refuse_command_owned(spec)  # before anything is staged: a proposal too
    coerced = _guard_value(spec, value)  # refuse before anything is staged or stored

    if maker_checker_enabled(db, tenant_id) and not may_approve:
        if spec.is_secret:
            raise ForbiddenError(
                "Secret values cannot be proposed for approval; "
                "ask a person with the approve permission to set it."
            )
        proposal_id = uuid.uuid4().hex
        _lock_pending(db, tenant_id)
        items = _pending(db, tenant_id)
        items[proposal_id] = {
            "domain": str(spec.domain),
            "key": spec.key,
            "value": coerced if not hasattr(coerced, "model_dump") else str(coerced),
            "reason": reason_text,
            "proposer": str(actor.party_id),
            # an approval is refused when the setting has changed since
            "seen": setting_version(db, tenant_id, str(spec.domain), spec.key),
            "was": str(_view(db, tenant_id, spec).value),
            "proposed_at": datetime.now(UTC).isoformat(),
        }
        _store_pending(db, tenant_id, items, actor, f"proposal {proposal_id}")
        _audit(
            db,
            tenant_id,
            actor,
            action=AUDIT_PROPOSE,
            entity_id=spec.key,
            reason=reason_text,
            details={
                "domain": str(spec.domain),
                "key": spec.key,
                "proposal_id": proposal_id,
            },
        )
        return WriteOutcome(
            _view(db, tenant_id, spec), applied=False, proposal_id=proposal_id
        )

    _apply(db, tenant_id, actor, spec, coerced, reason_text, action=AUDIT_UPDATE)
    return WriteOutcome(_view(db, tenant_id, spec), applied=True)


def clear_setting(
    db: Session,
    tenant_id: UUID,
    *,
    actor: Actor | None,
    domain: str,
    key: str,
    reason: object,
    may_approve: bool,
) -> SettingView:
    """Remove the tenant override so the setting inherits again (an audited write)."""
    actor = _require_actor(actor)
    reason_text = clean_reason(reason)
    spec = declared_spec(domain, key)
    require_manage(actor.access, str(spec.domain), spec.key)
    lock_page_of(db, tenant_id, str(spec.domain), spec.key)
    if maker_checker_enabled(db, tenant_id) and not may_approve:
        raise ForbiddenError(
            "With maker-checker on, only an approver can clear an override."
        )
    _refuse_unwritable(db, tenant_id, spec)
    clear_by_key(
        db,
        spec.domain,
        spec.key,
        tenant_id=tenant_id,
        changed_by=actor.change_context(reason_text),
    )
    _audit(
        db,
        tenant_id,
        actor,
        action=AUDIT_CLEAR,
        entity_id=spec.key,
        reason=reason_text,
        details={
            "domain": str(spec.domain),
            "key": spec.key,
            "is_secret": spec.is_secret,
        },
    )
    return _view(db, tenant_id, spec)


def _lock_page_for_proposal(db: Session, tenant_id: UUID, proposal_id: str) -> None:
    """Find the proposal's setting without the pending lock, take its page lock,
    and only then the pending lock (the order is always page, then pending)."""
    item = _pending(db, tenant_id).get(proposal_id)
    if item is not None:
        lock_page_of(db, tenant_id, item["domain"], item["key"])


def approve_proposal(
    db: Session,
    tenant_id: UUID,
    *,
    actor: Actor | None,
    proposal_id: str,
    reason: object,
) -> SettingView:
    """Apply a staged proposal. The proposer can never approve their own."""
    actor = _require_actor(actor)
    reason_text = clean_reason(reason)
    _lock_page_for_proposal(db, tenant_id, proposal_id)
    _lock_pending(db, tenant_id)
    items = _pending(db, tenant_id)
    item = items.get(proposal_id)
    if item is None:
        raise NotFoundError("Unknown proposal.")
    if item.get("proposer") == str(actor.party_id):
        raise ForbiddenError("A proposal must be approved by a different person.")
    spec = declared_spec(item["domain"], item["key"])
    require_decide(actor.access, str(spec.domain), spec.key)  # again, now
    # A proposal stored before a key became command-owned is refused, and stays
    # for a person to reject.
    refuse_command_owned(spec)
    if spec.is_secret:
        # The spec became secret after the proposal was staged; never apply a
        # staged plaintext value to a secret.
        raise ForbiddenError(
            "This setting is now secret; a staged value cannot be approved."
        )
    now = setting_version(db, tenant_id, str(spec.domain), spec.key)
    if item.get("seen") != now:
        raise ConflictError(
            f"{spec.label or spec.key} changed since this was proposed: it was "
            f"{item.get('was', 'not recorded')} then and is "
            f"{_view(db, tenant_id, spec).value} now. "
            "Reject this proposal and propose again.",
            code="record_changed",
        )
    del items[proposal_id]
    _apply(
        db,
        tenant_id,
        actor,
        spec,
        item["value"],
        f"{reason_text} (proposal {proposal_id})",
        action=AUDIT_APPROVE,
        extra={"proposal_id": proposal_id, "proposer": item.get("proposer")},
        require=require_decide,
    )
    _store_pending(db, tenant_id, items, actor, f"approved {proposal_id}")
    return _view(db, tenant_id, spec)


def reject_proposal(
    db: Session,
    tenant_id: UUID,
    *,
    actor: Actor | None,
    proposal_id: str,
    reason: object,
) -> None:
    actor = _require_actor(actor)
    reason_text = clean_reason(reason)
    _lock_page_for_proposal(db, tenant_id, proposal_id)
    _lock_pending(db, tenant_id)
    items = _pending(db, tenant_id)
    item = items.get(proposal_id)
    if item is None:
        raise NotFoundError("Unknown proposal.")
    require_decide(actor.access, item["domain"], item["key"])
    del items[proposal_id]
    _store_pending(db, tenant_id, items, actor, f"rejected {proposal_id}")
    _audit(
        db,
        tenant_id,
        actor,
        action=AUDIT_REJECT,
        entity_id=item["key"],
        reason=reason_text,
        details={
            "domain": item["domain"],
            "key": item["key"],
            "proposal_id": proposal_id,
        },
    )


# ── History and restore ─────────────────────────────────────────────────────


def list_history(
    db: Session,
    tenant_id: UUID,
    domain: str,
    key: str,
    *,
    limit: int = 50,
    access: Access | None = None,
) -> list[HistoryEntry]:
    spec = declared_spec(domain, key)
    require_read(access, str(spec.domain), spec.key)
    rows = db.scalars(
        select(DomainSettingHistory)
        .where(
            DomainSettingHistory.tenant_id == tenant_id,
            DomainSettingHistory.domain == str(spec.domain),
            DomainSettingHistory.key == spec.key,
        )
        .order_by(DomainSettingHistory.changed_at.desc(), DomainSettingHistory.id)
        .limit(max(1, min(limit, 200)))
    ).all()
    secret = spec.is_secret  # whatever a row says: it may predate the secret flag
    return [
        HistoryEntry(
            id=r.id,
            action=r.action.value if hasattr(r.action, "value") else str(r.action),
            changed_at=r.changed_at,
            changed_by_party_id=r.changed_by_party_id,
            reason=r.change_reason,
            value_before=None if secret else r.value_before,
            value_after=None if secret else r.value_after,
            secret_changed=r.secret_changed or secret,
            # A secret's past value is never shown or restored.
            restorable=not (r.secret_changed or secret),
        )
        for r in rows
    ]


def _typed_from_text(spec: SettingSpec[Any], text: str) -> object:
    """History holds text (JSON dumped); read it back by the type's storage."""
    if active_setting_value_types().require(spec.value_type).storage == "json":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise BadRequestError(
                "The recorded value is not readable as JSON."
            ) from exc
    return text


def restore_setting(
    db: Session,
    tenant_id: UUID,
    *,
    actor: Actor | None,
    history_id: UUID,
    reason: object,
    may_approve: bool,
) -> WriteOutcome:
    """Undo one recorded change: a NEW audited write of the value that preceded it.

    History is append-only and is never edited. Restoring a `create` (nothing
    preceded it) clears the override, which is also a new audited write. A
    secret is never restorable: its past values are not recorded.
    """
    actor = _require_actor(actor)
    reason_text = clean_reason(reason)
    row = db.scalar(
        select(DomainSettingHistory).where(
            DomainSettingHistory.id == history_id,
            DomainSettingHistory.tenant_id == tenant_id,
        )
    )
    if row is None:
        raise NotFoundError("Unknown history entry.")
    spec = declared_spec(str(row.domain), row.key)
    require_manage(actor.access, str(spec.domain), spec.key)
    lock_page_of(db, tenant_id, str(spec.domain), spec.key)
    if spec.is_secret or row.secret_changed:
        raise BadRequestError(
            "A secret value is never recorded, so it cannot be restored."
        )
    if maker_checker_enabled(db, tenant_id) and not may_approve:
        raise ForbiddenError(
            "With maker-checker on, only an approver can restore a value."
        )
    if row.value_before is None:
        if row.action != SettingChangeAction.create:
            raise BadRequestError(
                "This history entry holds no earlier value to restore."
            )
        _refuse_unwritable(db, tenant_id, spec)
        clear_by_key(
            db,
            spec.domain,
            spec.key,
            tenant_id=tenant_id,
            changed_by=actor.change_context(reason_text),
        )
        _audit(
            db,
            tenant_id,
            actor,
            action=AUDIT_RESTORE,
            entity_id=spec.key,
            reason=reason_text,
            details={
                "domain": str(spec.domain),
                "key": spec.key,
                "restored_from": str(history_id),
                "result": "override_cleared",
            },
        )
    else:
        _apply(
            db,
            tenant_id,
            actor,
            spec,
            _typed_from_text(spec, row.value_before),
            reason_text,
            action=AUDIT_RESTORE,
            extra={"restored_from": str(history_id)},
        )
    return WriteOutcome(_view(db, tenant_id, spec), applied=True)
