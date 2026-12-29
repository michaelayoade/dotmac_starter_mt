"""JSON export and import (with preview) of tenant setting overrides.

- **Export** carries tenant OVERRIDES of declared, non-secret, non-internal
  settings. A secret-typed value is never exported, not even encrypted; its
  NAME is listed under `secrets_omitted` so an operator knows to re-enter it.
- **Import** is two steps. `plan_import` is a pure preview: every entry is
  `change`, `unchanged` or `refused` (undeclared, internal, secret, invalid).
  `apply_import` re-plans from the posted payload, refuses on any `refused`
  entry (all-or-nothing) and on drift (the plan digest covers the CURRENT
  values, so a setting that moved since the preview is a conflict), then
  applies each change as an ordinary audited write with the operator's reason.

Stateless: the preview is recomputed, never stored.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_admin import resolve_with_source
from dotmac_kernel.settings_resolver import stored_at
from sqlalchemy.orm import Session

from dotmac_settings_admin import service
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.specs import INTERNAL_KEYS

EXPORT_FORMAT = "dotmac.settings-export.v1"
MAX_ENTRIES = 500


@dataclass(frozen=True, slots=True)
class PlanEntry:
    domain: str
    key: str
    status: str  # change | unchanged | refused
    detail: str
    current: object | None
    new: object | None
    line: int = 0  # the entry's place in the document, from 1


@dataclass(frozen=True, slots=True)
class ImportPlan:
    entries: tuple[PlanEntry, ...]
    digest: str

    @property
    def refused(self) -> tuple[PlanEntry, ...]:
        return tuple(e for e in self.entries if e.status == "refused")

    @property
    def changes(self) -> tuple[PlanEntry, ...]:
        return tuple(e for e in self.entries if e.status == "change")

    @property
    def ok(self) -> bool:
        return not self.refused


def _canon(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))


def export_settings(
    db: Session, tenant_id: UUID, access: Access | None = None
) -> dict[str, Any]:
    scope = SettingScope.tenant(tenant_id)
    settings: list[dict[str, Any]] = []
    omitted: list[str] = []
    for spec in service._editable_specs():
        if access is not None and not access.may_read(str(spec.domain), spec.key):
            continue  # only what this person may read
        name = f"{spec.domain}/{spec.key}"
        if spec.is_secret:
            omitted.append(name)  # name only; never a value, never even set/unset
            continue
        stored = stored_at(db, spec.domain, spec.key, scope=scope)
        if stored is None or not stored.valid:
            continue
        value, _ = resolve_with_source(db, spec.domain, spec.key, tenant_id=tenant_id)
        settings.append({"domain": str(spec.domain), "key": spec.key, "value": value})
    return {
        "format": EXPORT_FORMAT,
        "settings": settings,
        "secrets_omitted": sorted(omitted),
    }


def parse_payload(raw: object) -> list[dict[str, Any]]:
    if isinstance(raw, str | bytes):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise BadRequestError("The import is not valid JSON.") from exc
    if not isinstance(raw, dict) or raw.get("format") != EXPORT_FORMAT:
        raise BadRequestError(f"The import must be a {EXPORT_FORMAT} document.")
    items = raw.get("settings")
    if not isinstance(items, list) or len(items) > MAX_ENTRIES:
        raise BadRequestError(
            f"`settings` must be a list of at most {MAX_ENTRIES} entries."
        )
    for item in items:
        if not isinstance(item, dict) or not {"domain", "key", "value"} <= set(item):
            raise BadRequestError("Every entry needs domain, key and value.")
    return items


def plan_import(
    db: Session, tenant_id: UUID, raw: object, access: Access | None = None
) -> ImportPlan:
    entries: list[PlanEntry] = []
    seen: set[tuple[str, str]] = set()
    for item in parse_payload(raw):
        domain, key, value = str(item["domain"]), str(item["key"]), item["value"]
        ident = (domain, key)
        if ident in seen:
            entries.append(
                PlanEntry(domain, key, "refused", "duplicate entry", None, None)
            )
            continue
        seen.add(ident)
        if ident in INTERNAL_KEYS:
            entries.append(
                PlanEntry(domain, key, "refused", "internal key", None, None)
            )
            continue
        try:
            spec = service.declared_spec(domain, key)
        except Exception:
            entries.append(
                PlanEntry(domain, key, "refused", "undeclared setting", None, None)
            )
            continue
        owner_place = service.command_owned_place(str(spec.domain), spec.key)
        if owner_place is not None:
            entries.append(
                PlanEntry(
                    domain,
                    key,
                    "refused",
                    f"changed only in {owner_place}",
                    None,
                    None,
                )
            )
            continue
        from dotmac_settings_admin.workspace import read_only

        if read_only(str(spec.domain), spec.key):
            entries.append(PlanEntry(domain, key, "refused", "read-only", None, None))
            continue
        if access is not None and not access.may_manage(domain, key):
            entries.append(
                PlanEntry(domain, key, "refused", "not permitted", None, None)
            )
            continue
        if spec.is_secret:
            entries.append(
                PlanEntry(
                    domain,
                    key,
                    "refused",
                    "secret values are never imported",
                    None,
                    None,
                )
            )
            continue
        try:
            coerced = service._guard_value(spec, value)
        except BadRequestError:
            entries.append(
                PlanEntry(domain, key, "refused", "not a valid value", None, None)
            )
            continue
        stored = stored_at(
            db, spec.domain, spec.key, scope=SettingScope.tenant(tenant_id)
        )
        current, _ = resolve_with_source(db, spec.domain, spec.key, tenant_id=tenant_id)
        has = stored is not None
        same = has and _canon(current) == _canon(coerced)
        entries.append(
            PlanEntry(
                domain,
                key,
                "unchanged" if same else "change",
                "",
                current if has else None,
                coerced,
            )
        )
    entries = [replace(e, line=i) for i, e in enumerate(entries, 1)]
    digest = hashlib.sha256(
        _canon(
            [
                [e.domain, e.key, e.current, e.new]
                for e in entries
                if e.status == "change"
            ]
        ).encode()
    ).hexdigest()
    return ImportPlan(tuple(entries), digest)


def canonical_document(plan: ImportPlan) -> str:
    """The plan's changes as a clean document: only known keys and their checked
    values, never anything else the uploaded file carried."""
    return json.dumps(
        {
            "format": EXPORT_FORMAT,
            "settings": [
                {"domain": e.domain, "key": e.key, "value": e.new} for e in plan.changes
            ],
        },
        sort_keys=True,
        default=str,
    )


def _lock_document_pages(db: Session, tenant_id: UUID, raw: object) -> None:
    """Every page lock the document needs, in one order, BEFORE anything is read."""
    refs = set()
    for item in parse_payload(raw):
        try:
            spec = service.declared_spec(str(item["domain"]), str(item["key"]))
        except Exception:  # noqa: S112 - an undeclared key has no page to lock
            continue
        refs.add((str(spec.domain), spec.key))
    for ref in sorted(refs, key=lambda r: (_page_code(r[0], r[1]), r)):
        service.lock_page_of(db, tenant_id, *ref)


def _page_code(area: str, key: str) -> str:
    from dotmac_settings_admin import workspace

    registry = workspace._REGISTRY.get()
    page = registry.page_of(area, key) if registry is not None else None
    return page.code if page is not None else ""


def apply_import(
    db: Session,
    tenant_id: UUID,
    *,
    actor: service.Actor | None,
    raw: object,
    reason: object,
    expected_digest: str,
    may_approve: bool,
) -> int:
    """Apply a previewed import. Returns the number of settings changed."""
    actor = service._require_actor(actor)
    reason_text = service.clean_reason(reason)
    if service.maker_checker_enabled(db, tenant_id) and not may_approve:
        raise ForbiddenError(
            "With maker-checker on, only an approver can apply an import."
        )
    _lock_document_pages(db, tenant_id, raw)  # lock first; then read and plan
    plan = plan_import(db, tenant_id, raw, actor.access)
    if not plan.ok:
        # Line numbers and reasons only: a mistyped key may be a secret typed in
        # the wrong place, so no key and no value is ever repeated back.
        raise BadRequestError(
            "The import has refused entries: "
            + ", ".join(f"line {e.line} ({e.detail})" for e in plan.refused)
        )
    if plan.digest != expected_digest:
        raise ConflictError(
            "The settings changed since the preview; review the import again."
        )
    for entry in plan.changes:
        spec = service.declared_spec(entry.domain, entry.key)
        service._apply(
            db,
            tenant_id,
            actor,
            spec,
            entry.new,
            reason_text,
            action=service.AUDIT_IMPORT,
            extra={"import_digest": plan.digest},
        )
    return len(plan.changes)
