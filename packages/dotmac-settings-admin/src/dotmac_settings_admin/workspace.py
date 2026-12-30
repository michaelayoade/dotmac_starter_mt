"""The settings workspace: what the landing and the field pages need, apart from
drawing and HTTP.

Pages come from the modules' declarations (`SettingsPageSpec`); this module only
composes them. Rules it keeps:

* Every name on screen is a declared word (the page title and group title by
  their own `LocalizedText`, a field by the id `<owner>.field_<area>_<key>`). A
  field without a declared word is reported by `missing_field_words` (a test),
  and drawn as "Unnamed" rather than as its raw key.
* A person sees a page with its read permission, or for the fields they may
  change (`access.rights_of`), and changes a field only with that field's own
  manage permission. A `system` field, a field whose
  condition is off, and a `personal` setting are never writable here.
* A secret is write-only: the page says set or not set; blank keeps it.
* One save is all or nothing, carries the version the person opened, and a
  colleague's change in between is named and nothing is overwritten.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import available_timezones

from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError, NotFoundError
from dotmac_kernel.messaging.handlers import HeldBack, held_back
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.money import listed_currencies
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_crypto import SettingsEncryptionError
from dotmac_kernel.settings_models import (
    PERSONAL_DOMAIN,
    DomainSettingHistory,
    SettingDomain,
)
from dotmac_kernel.settings_pages import (
    FeatureOn,
    SettingIs,
    SettingsField,
    SettingsPageRegistry,
    SettingsPageSpec,
    field_token,
)
from dotmac_kernel.settings_resolver import (
    get_spec,
    resolve_strict,
    resolve_value,
    resolve_with_source,
    stored_at,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_settings_admin import service
from dotmac_settings_admin.access import rights_of
from dotmac_settings_admin.workspace_words import OWNER as _WORDS_OWNER

logger = logging.getLogger(__name__)

READ = "settings_admin.read"
SAMPLE_MOMENT = datetime(2026, 12, 19, 13, 45, tzinfo=UTC)

#: Writes by any road (page, API, import, approval) are checked against the
#: declared pages for the request being served. Bound per request by `bind`.
_REGISTRY: ContextVar[SettingsPageRegistry | None] = ContextVar(
    "settings_admin_pages", default=None
)

#: Choices of a field that is picked from a fixed list. Keyed by (area, key);
#: a callable returning (value, label) pairs. Declared here for the fields this
#: module owns; another module's `choice` field names its options with words
#: `<owner>.option_<area>_<key>_<value>`.
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d.%m.%Y")
DATETIME_FORMATS = tuple(f"{d} %H:%M" for d in DATE_FORMATS)


def _format_options(formats: Sequence[str]) -> Callable[[str], list[tuple[str, str]]]:
    def options(current: str) -> list[tuple[str, str]]:
        values = list(formats)
        if current and current not in values:
            values.append(current)
        out = []
        for v in values:
            try:
                out.append((v, SAMPLE_MOMENT.strftime(v)))
            except ValueError:
                continue
        return out

    return options


def _zone_options(current: str) -> list[tuple[str, str]]:
    zones = sorted(available_timezones() | ({current} if current else set()))
    return [(z, z.replace("_", " ")) for z in zones]


def _currency_options(current: str) -> list[tuple[str, str]]:
    listed = [unit.code for unit in listed_currencies()]
    return [("", ""), *((code, code) for code in listed)]


OPTIONS: dict[tuple[str, str], Callable[[str], list[tuple[str, str]]]] = {
    ("display", "timezone"): _zone_options,
    ("display", "date_format"): _format_options(DATE_FORMATS),
    ("display", "datetime_format"): _format_options(DATETIME_FORMATS),
    ("display", "currency"): _currency_options,
}


def bind(registry: SettingsPageRegistry | None) -> None:
    _REGISTRY.set(registry)


def read_only(area: str, key: str) -> bool:
    """A setting its owner declared `system` (no page, or a page field marked
    system): shown where it is shown, never changed by a person, on any road."""
    if service.command_owned_place(area, key) is not None:
        return True
    registry = _REGISTRY.get()
    if registry is None:
        return False
    if registry.exempt_reason(area, key) == "system":
        return True
    found = _find(registry, area, key)
    return found is not None and found[1].shown == "system"


def refuse_unwritable(db: Session, tenant_id: UUID, spec: Any) -> None:
    """Called on EVERY write path: a declared `system` field, or a field whose
    condition is off, cannot be written. Turning the condition on and writing the
    dependent field are two saves: one save refuses the whole page."""
    registry = _REGISTRY.get()
    if registry is None:
        return
    if read_only(str(spec.domain), spec.key):
        raise ForbiddenError("This setting is read-only here.")
    found = _find(registry, str(spec.domain), spec.key)
    if found is None:
        return
    page, f = found
    if f.shown == "system" or not condition_on(db, tenant_id, f):
        raise ForbiddenError("This setting cannot be changed here.")


def _find(
    registry: SettingsPageRegistry, area: str, key: str
) -> tuple[SettingsPageSpec, SettingsField] | None:
    page = registry.page_of(area, key)
    if page is None:
        return None
    for f in page.fields:
        if f.ref == (area, key):
            return page, f
    return None


def condition_on(db: Session, tenant_id: UUID, f: SettingsField) -> bool:
    when = f.when
    if when is None:
        return True
    if isinstance(when, FeatureOn):
        from dotmac_kernel.flag_models import resolve_flag

        return bool(resolve_flag(db, when.flag, tenant_id=tenant_id).value)
    if isinstance(when, SettingIs):
        return (
            resolve_value(db, SettingDomain(when.area), when.key, tenant_id=tenant_id)
            == when.value
        )
    return False


# ── Words ───────────────────────────────────────────────────────────────────


def field_word_id(owner: str, area: str, key: str) -> str:
    safe = f"{area}_{key}".replace(".", "_").replace("-", "_")
    return f"{owner}.field_{safe}"


def option_word_id(owner: str, area: str, key: str, value: str) -> str:
    safe = f"{area}_{key}_{value}".replace(".", "_").replace("-", "_")
    return f"{owner}.option_{safe}"


def missing_field_words(registry: SettingsPageRegistry, wording: Any) -> list[str]:
    """Field word ids a page needs and no module declares. A test fails on any."""
    missing = []
    for page in registry.pages():
        owner = registry.owner(page.code)
        for f in page.fields:
            word = field_word_id(owner, f.area, f.key)
            try:
                wording.default_word(word)
            except KeyError:
                missing.append(word)
    return missing


class Words:
    """Tenant words of every module, looked up by id, never raising."""

    def __init__(self, wording: Any, db: Session, tenant_id: UUID) -> None:
        self._wording = wording
        self._chosen: dict[str, str] = {}
        self._own = dict[str, str]()
        if wording is not None:
            from dotmac_kernel.wording import load_words

            for module in wording.modules():
                try:
                    self._chosen.update(load_words(db, wording, tenant_id, module))
                except (ValueError, KeyError):
                    continue

    def get(self, message_id: str, default: str | None = None) -> str | None:
        if message_id in self._chosen:
            return self._chosen[message_id]
        if self._wording is not None:
            try:
                return str(self._wording.default_word(message_id))
            except KeyError:
                pass
        return default

    def text(self, localized: Any) -> str:
        return str(self.get(localized.message_id, localized.default))


# ── Rows ────────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class FieldRow:
    index: int
    token: str
    area: str
    key: str
    label: str
    widget: str
    value: str
    options: list[tuple[str, str]]
    state: str  # default | company | platform
    changed: bool
    attention: bool
    secret: bool
    secret_set: bool
    shown: str
    readable: bool
    writable: bool
    has_override: bool
    section: str = ""
    kind: str = "text"
    error: str | None = None
    unreadable: bool = False  # a stored secret that cannot be decrypted here
    #: A link's switch that is off: what was held back. Else ``None``.
    held_back: HeldBack | None = None


@dataclass(slots=True)
class PageView:
    page: SettingsPageSpec
    owner: str
    title: str
    group_label: str
    rows: list[FieldRow] = field(default_factory=list)
    version: str = ""


_KINDS = {
    "switch": "switch",
    "number": "number",
    "choice": "choice",
    "searchable_choice": "choice",
    "colour": "colour",
    "text": "text",
}


def sections_of(
    registry: SettingsPageRegistry,
    words: Words,
    page: SettingsPageSpec,
    rows: list[FieldRow],
) -> list[dict[str, Any]]:
    """The page's declared sections, in order, each with the rows it holds."""
    out = []
    for sec in page.sections:
        held = [r for r in rows if r.section == sec.code]
        if held:
            out.append({"id": sec.code, "label": words.text(sec.title), "rows": held})
    return out


def _can(db: Session, tenant: Tenant, party: Party, code: str | None) -> bool:
    return bool(authorize_party(db, tenant=tenant, party=party, code=code or READ))


def page_read(
    db: Session, tenant: Tenant, party: Party, page: SettingsPageSpec
) -> bool:
    """The page's own read right: what is said about the page as a whole."""
    return _can(db, tenant, party, page.read or READ)


def page_may_read(
    db: Session, tenant: Tenant, party: Party, page: SettingsPageSpec
) -> bool:
    """May the page be opened: the page's read right, or one of its fields is seen
    by who may change it (`rights_of`). Only the fields seen are then drawn."""
    if page_read(db, tenant, party, page):
        return True
    for f in page.fields:
        see, change = rights_of(page, f)
        if (
            change in see[1:]
            and f.area != str(PERSONAL_DOMAIN)
            and _can(db, tenant, party, change)
            and condition_on(db, tenant.id, f)
        ):
            return True
    return False


def _display(spec: Any, value: object) -> str:
    if spec.value_type == "boolean" or isinstance(value, bool):
        return "1" if value else "0"
    return "" if value is None else str(value)


def safe_resolve(db: Session, spec: Any, tenant_id: UUID) -> tuple[Any, str, bool]:
    """``(value, source, unreadable)``. A stored secret that cannot be decrypted
    (package or key missing, wrong key) never takes a page down: it is reported as
    unreadable, with one log line that names the setting and never a value."""
    try:
        value, source = resolve_with_source(
            db, spec.domain, spec.key, tenant_id=tenant_id
        )
        return value, source, False
    except Exception as exc:
        if not spec.is_secret:
            raise
        logger.warning(
            "secret setting %s/%s cannot be read (%s)",
            spec.domain,
            spec.key,
            type(exc).__name__,
        )
        return None, "tenant", True


class _Opaque:
    """Stands for a stored secret whose row could not be read at all."""

    valid = False


def safe_stored(db: Session, spec: Any, tenant_id: UUID) -> tuple[Any, bool]:
    """``(stored row or None, unreadable)``: reading a stored secret may need the
    key; when it cannot be read the row still exists (it is set), never a 500."""
    try:
        return (
            stored_at(db, spec.domain, spec.key, scope=SettingScope.tenant(tenant_id)),
            False,
        )
    except Exception as exc:
        if not spec.is_secret:
            raise
        logger.warning(
            "secret setting %s/%s cannot be read (%s)",
            spec.domain,
            spec.key,
            type(exc).__name__,
        )
        return _Opaque(), True


def secret_readable(db: Session, spec: Any, tenant_id: UUID) -> bool:
    """Can the stored secret be decrypted with the key in force? Checked by the
    kernel's strict read; its value is dropped at once and never logged."""
    try:
        resolve_strict(db, spec, scope=SettingScope.tenant(tenant_id))
        return True
    except Exception as exc:
        logger.warning(
            "secret setting %s/%s cannot be read (%s)",
            spec.domain,
            spec.key,
            type(exc).__name__,
        )
        return False


def build_rows(
    db: Session,
    tenant: Tenant,
    party: Party,
    registry: SettingsPageRegistry,
    page: SettingsPageSpec,
    words: Words,
) -> list[FieldRow]:
    owner = registry.owner(page.code)
    rows: list[FieldRow] = []
    for i, f in enumerate(page.fields):
        if f.area == str(PERSONAL_DOMAIN):
            continue
        if not condition_on(db, tenant.id, f):
            continue
        see, change = rights_of(page, f)
        if not any(_can(db, tenant, party, code) for code in see):
            continue
        try:
            spec = get_spec(SettingDomain(f.area), f.key)
        except KeyError:
            continue
        value, source, unreadable = safe_resolve(db, spec, tenant.id)
        stored, opaque = safe_stored(db, spec, tenant.id)
        unreadable = unreadable or opaque
        if spec.is_secret and stored is not None and not unreadable:
            unreadable = not secret_readable(db, spec, tenant.id)
        label = words.get(field_word_id(owner, f.area, f.key)) or str(
            words.get(f"{_WORDS_OWNER}.unnamed", "")
        )
        writable = f.shown != "system" and _can(db, tenant, party, change)
        text = "" if spec.is_secret else _display(spec, value)
        choices = _options_for(owner, f, spec, text, words, db, tenant.id)
        on_off = spec.value_type == "boolean"
        if on_off:
            choices = []
        rows.append(
            FieldRow(
                index=i,
                token=field_token(f.area, f.key),
                area=f.area,
                key=f.key,
                label=label,
                widget="switch" if on_off else f.widget,
                value=text,
                options=choices,
                state={"tenant": "company", "platform": "platform"}.get(
                    source, "default"
                ),
                changed=stored is not None,
                attention=unreadable or (stored is not None and not stored.valid),
                unreadable=unreadable,
                secret=spec.is_secret,
                secret_set=stored is not None,
                shown=f.shown,
                readable=True,
                writable=writable,
                has_override=stored is not None,
                section=f.section or "",
                held_back=held_back(db, tenant.id, f.area, f.key) if on_off else None,
                kind=_KINDS.get("switch" if on_off else f.widget, "text"),
            )
        )
    return rows


def _options_for(
    owner: str,
    f: SettingsField,
    spec: Any,
    current: str,
    words: Words,
    db: Session | None = None,
    tenant_id: UUID | None = None,
) -> list[tuple[str, str]]:
    if spec.choices is not None:
        if db is None:  # a recorded value is read as it is
            return []
        listed = list(spec.choices(db, tenant_id))
        if current and current not in {value for value, _ in listed}:
            said = str(words.get(f"{_WORDS_OWNER}.not_found_choose"))
            listed.append((current, f"{current}: {said}"))
        return [("", str(words.get(f"{_WORDS_OWNER}.not_chosen"))), *listed]
    provider = OPTIONS.get((f.area, f.key))
    if provider is not None:
        return provider(current)
    if spec.allowed:
        return [
            (
                v,
                words.get(option_word_id(owner, f.area, f.key, v))
                or str(words.get(f"{_WORDS_OWNER}.unnamed", "")),
            )
            for v in sorted(spec.allowed)
        ]
    return []


def version_of(db: Session, tenant_id: UUID, page: SettingsPageSpec) -> str:
    """A fingerprint of the page's change history, never of any value: a secret
    changing moves it too, and nothing in it can be read back."""
    parts = []
    for f in page.fields:
        parts.append(f"{f.area}/{f.key}")  # the fields and their order are part of it
        row = db.execute(
            select(DomainSettingHistory.id)
            .where(
                DomainSettingHistory.tenant_id == tenant_id,
                DomainSettingHistory.domain == f.area,
                DomainSettingHistory.key == f.key,
            )
            .order_by(DomainSettingHistory.changed_at.desc(), DomainSettingHistory.id)
            .limit(1)
        ).first()
        parts.append(str(row[0]) if row else "-")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def last_changer(db: Session, tenant_id: UUID, page: SettingsPageSpec) -> str | None:
    """Name of the person who made the newest change on this page."""
    best = None
    for f in page.fields:
        row = db.execute(
            select(
                DomainSettingHistory.changed_at,
                DomainSettingHistory.changed_by_party_id,
            )
            .where(
                DomainSettingHistory.tenant_id == tenant_id,
                DomainSettingHistory.domain == f.area,
                DomainSettingHistory.key == f.key,
            )
            .order_by(DomainSettingHistory.changed_at.desc())
            .limit(1)
        ).first()
        if row and (best is None or row[0] > best[0]):
            best = row
    if best is None or best[1] is None:
        return None
    party = db.get(Party, best[1])
    return getattr(party, "display_name", None) if party else None


# ── Navigation ──────────────────────────────────────────────────────────────


def search_matches(
    registry: SettingsPageRegistry,
    words: Words,
    query: str,
    page: SettingsPageSpec,
    groups: Mapping[str, str],
) -> bool:
    """Page title, group title, declared search words and field names. Never a
    value, and never a secret's state."""
    q = query.strip().lower()
    if not q:
        return True
    owner = registry.owner(page.code)
    haystack = [words.text(page.title), groups.get(page.group, ""), *page.search]
    haystack += [
        str(words.get(field_word_id(owner, f.area, f.key), "")) for f in page.fields
    ]
    return any(q in h.lower() for h in haystack)


# ── Saving ──────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class SaveResult:
    saved: bool = False
    proposed: bool = False
    errors: dict[int, str] = field(default_factory=dict)
    stale_by: str | None = None
    stale: bool = False
    refused: bool = False
    reason_missing: bool = False


def _typed(spec: Any, text: str) -> object:
    vt = str(spec.value_type)
    if vt == "boolean":
        if text not in ("0", "1"):
            raise ValueError("not a choice")
        return text == "1"
    if vt == "integer":
        return int(text)
    if vt in ("float", "number", "decimal"):
        return float(text)
    return text


def lock_page(db: Session, tenant_id: UUID, page_code: str) -> None:
    """One save at a time per tenant and page: a database transaction lock held
    until this request's transaction ends. The next save waits, then re-reads the
    version under the lock and, if it moved, is answered as changed by a
    colleague. (Only Postgres has the lock; other databases serialise anyway.)"""
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"settings_page:{tenant_id}:{page_code}"},
        )


def save_page(
    db: Session,
    tenant: Tenant,
    party: Party,
    registry: SettingsPageRegistry,
    page: SettingsPageSpec,
    words: Words,
    form: Mapping[str, Any],
    actor: service.Actor,
    may_approve: bool,
) -> SaveResult:
    """Validate everything, then write everything or nothing."""
    result = SaveResult()
    lock_page(db, tenant.id, page.code)  # BEFORE the version is read
    if str(form.get("version", "")) != version_of(db, tenant.id, page):
        result.stale = True
        # the last change may be of a field this person does not see
        if page_read(db, tenant, party, page):
            result.stale_by = last_changer(db, tenant.id, page)
        return result
    reason = str(form.get("reason", "")).strip()
    if not reason:
        result.reason_missing = True
        return result
    rows = {r.index: r for r in build_rows(db, tenant, party, registry, page, words)}
    plan: list[tuple[FieldRow, object | None, bool]] = []  # row, value, clear
    tokens = {field_token(f.area, f.key) for f in page.fields}
    if any(
        name[:2] in ("v_", "d_") and name[2:] not in tokens and value not in ("", None)
        for name, value in form.items()
    ):
        result.refused = True  # a setting that isn't on this page
    for index, f in enumerate(page.fields):
        row = rows.get(index)
        name = f"v_{field_token(f.area, f.key)}"
        use_default = f"d_{field_token(f.area, f.key)}" in form
        submitted = form.get(name)
        if row is None:
            if submitted not in (None, "") or use_default:
                result.refused = True  # a field that is off / hidden / personal
            continue
        spec = get_spec(SettingDomain(f.area), f.key)
        if str(spec.value_type) == "boolean" and submitted in ("on", "off"):
            submitted = "1" if submitted == "on" else "0"  # the shared switch
        if row.secret:
            wants = bool(str(submitted or ""))
            if not wants and not use_default:
                continue
        elif use_default:
            if not row.has_override:
                continue
        elif submitted is None or str(submitted) == row.value:
            continue
        if not row.writable:
            result.refused = True
            continue
        if use_default:
            plan.append((row, None, True))
            continue
        try:
            value = _typed(spec, str(submitted))
            if spec.choices is not None and value not in dict(row.options):
                raise ValueError("not a choice")
            service._guard_value(spec, value)
        except (ValueError, BadRequestError):
            result.errors[index] = str(words.get(f"{_WORDS_OWNER}.invalid"))
            continue
        plan.append((row, value, False))
    if result.errors or result.refused:
        return result
    if not plan:
        return result
    when = datetime.now(UTC)
    stamped = replace(actor, changed_at=when)
    try:
        _write_plan(db, tenant, plan, stamped, reason, may_approve, result)
    except (ForbiddenError, SettingsEncryptionError):
        # A secret cannot be held without a key, or the write is not this
        # person's to do (an override cleared while changes are approved): refuse
        # the whole save, say so, and never echo anything (the savepoint has
        # already rolled back).
        result.refused = True
        result.proposed = False
        return result
    result.saved = not result.proposed
    return result


def _write_plan(
    db: Session,
    tenant: Tenant,
    plan: list[tuple[FieldRow, object | None, bool]],
    stamped: service.Actor,
    reason: str,
    may_approve: bool,
    result: SaveResult,
) -> None:
    with db.begin_nested():
        for row, value, clear in plan:
            if clear:
                service.clear_setting(
                    db,
                    tenant.id,
                    actor=stamped,
                    domain=row.area,
                    key=row.key,
                    reason=reason,
                    may_approve=may_approve,
                )
                continue
            outcome = service.write_setting(
                db,
                tenant.id,
                actor=stamped,
                domain=row.area,
                key=row.key,
                value=value,
                reason=reason,
                may_approve=may_approve,
            )
            result.proposed = result.proposed or not outcome.applied


def restore_change(
    db: Session,
    tenant: Tenant,
    registry: SettingsPageRegistry,
    page: SettingsPageSpec,
    history_id: UUID,
    actor: service.Actor,
    reason: str,
    may_approve: bool,
    writable: set[tuple[str, str]] | None = None,
) -> int:
    """Undo ONE recorded change: every setting row of the page saved at the same
    moment by the same person. Returns how many settings were restored."""
    lock_page(db, tenant.id, page.code)
    row = db.scalar(
        select(DomainSettingHistory).where(
            DomainSettingHistory.id == history_id,
            DomainSettingHistory.tenant_id == tenant.id,
        )
    )
    refs = {f.ref for f in page.fields if f.area != str(PERSONAL_DOMAIN)}
    if row is None or (str(row.domain), row.key) not in refs:
        raise BadRequestError("Unknown history entry.")
    same = db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.tenant_id == tenant.id,
            DomainSettingHistory.changed_at == row.changed_at,
            DomainSettingHistory.changed_by_party_id == row.changed_by_party_id,
        )
    ).all()
    chosen = [r for r in same if (str(r.domain), r.key) in refs]
    if writable is not None and any(
        (str(r.domain), r.key) not in writable for r in chosen
    ):
        raise ForbiddenError("You may not restore every setting in this change.")
    with db.begin_nested():
        for r in chosen:
            service.restore_setting(
                db,
                tenant.id,
                actor=actor,
                history_id=r.id,
                reason=reason,
                may_approve=may_approve,
            )
    return len(chosen)


def _label_of_value(
    owner: str,
    f: SettingsField,
    spec: Any,
    text: str | None,
    words: Words,
    db: Session | None = None,
    tenant_id: UUID | None = None,
) -> str:
    """A recorded value as a person reads it: a choice by its label, a switch as
    On/Off, never a stored code. A secret is never here."""
    if text is None:
        return str(words.get(f"{_WORDS_OWNER}.secret_unset"))
    if str(spec.value_type) == "boolean":
        on = text.strip().lower() in ("true", "1")
        return str(words.get(f"{_WORDS_OWNER}.{'on' if on else 'off'}"))
    for value, label in _options_for(owner, f, spec, text, words, db, tenant_id):
        if value == text:
            return label
    return text


def history_rows(
    db: Session,
    tenant_id: UUID,
    page: SettingsPageSpec,
    row: FieldRow,
    words: Words,
    registry: SettingsPageRegistry | None = None,
) -> list[dict[str, Any]]:
    """History of ONE setting: who, when, why, before and after, in words.
    A `personal` setting and a secret's values never appear."""
    if row.area == str(PERSONAL_DOMAIN):
        return []
    f = next(x for x in page.fields if x.ref == (row.area, row.key))
    spec = get_spec(SettingDomain(row.area), row.key)
    owner_key = f"{_WORDS_OWNER}"
    owner = registry.owner(page.code) if registry is not None else ""
    entries = service.list_history(db, tenant_id, row.area, row.key)
    out = []
    for e in entries:
        who = None
        if e.changed_by_party_id is not None:
            person = db.get(Party, e.changed_by_party_id)
            who = getattr(person, "display_name", None)
        secret = row.secret or e.secret_changed
        said_before = said_after = None
        if secret:  # whether there was one, never what it was
            was = "secret_unset" if e.action == "create" else "secret_set"
            now = "secret_unset" if e.action == "delete" else "secret_set"
            said_before = str(words.get(f"{owner_key}.{was}"))
            said_after = str(words.get(f"{owner_key}.{now}"))
        out.append(
            {
                "id": e.id,
                "when": e.changed_at,
                "by": who or str(words.get(f"{owner_key}.a_colleague")),
                "reason": e.reason or "",
                "before": said_before
                if secret
                else _label_of_value(
                    owner, f, spec, e.value_before, words, db, tenant_id
                ),
                "after": said_after
                if secret
                else _label_of_value(
                    owner, f, spec, e.value_after, words, db, tenant_id
                ),
                "restorable": e.restorable and not secret,
            }
        )
    return out


def proposal_label(
    registry: SettingsPageRegistry, words: Words, proposal: Mapping[str, Any]
) -> str:
    """A waiting proposal by name, never its key: a page's field by its declared
    word, a module's words by the module, any other setting by its own label."""
    area, key = str(proposal.get("domain")), str(proposal.get("key"))
    found = _find(registry, area, key)
    unnamed = str(words.get(f"{_WORDS_OWNER}.unnamed"))
    if found is None:
        if area == "wording" and key.endswith(".words"):
            module = words.get(f"{key.removesuffix('.words')}.module_name")
            if module:
                return f"{words.get(f'{_WORDS_OWNER}.tool_words')}: {module}"
            return unnamed
        try:
            return str(service.declared_spec(area, key).label or unnamed)
        except NotFoundError:
            return unnamed
    page, f = found
    owner = registry.owner(page.code)
    return str(words.get(field_word_id(owner, f.area, f.key)) or unnamed)


def proposal_values(
    db: Session,
    tenant_id: UUID,
    registry: SettingsPageRegistry,
    words: Words,
    proposal: Mapping[str, Any],
) -> tuple[str, str] | None:
    """``(value now, proposed value)`` in the page's words; nothing for a secret,
    for a module's words or for a setting no longer declared."""
    area, key = str(proposal.get("domain")), str(proposal.get("key"))
    if area == "wording" and key.endswith(".words"):
        return None
    try:
        spec = service.declared_spec(area, key)
    except NotFoundError:
        return None
    if spec.is_secret:
        return None
    found = _find(registry, area, key)

    def said(value: object) -> str:
        if isinstance(value, dict | list):
            return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        text = _display(spec, value)
        if not text:
            return str(words.get(f"{_WORDS_OWNER}.secret_unset"))
        if found is None:
            return text
        page, f = found
        return _label_of_value(
            registry.owner(page.code), f, spec, text, words, db, tenant_id
        )

    return said(proposal.get("current")), said(proposal.get("value"))
