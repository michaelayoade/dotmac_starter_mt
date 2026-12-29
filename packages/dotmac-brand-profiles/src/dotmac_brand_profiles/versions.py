"""The brand on the kernel's versions pages: one draft beside the history.

What is in force is the newest row of `brand_profile_versions`, which only
grows. A draft is one row of its own that may be changed and thrown away;
publishing it saves it as the next version, with the version it was last saved
against, so a change made meanwhile refuses it. The record of these pages is the
organisation: its id is the path parameter."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.models import Party
from dotmac_kernel.record_versions import (
    ContentField,
    Drawn,
    FileInput,
    Heading,
    Version,
    Versioned,
)
from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_brand_profiles import pages
from dotmac_brand_profiles.brand_values import project_stylesheet
from dotmac_brand_profiles.models import (
    BrandProfile,
    BrandProfileDraft,
    BrandProfileVersion,
)
from dotmac_brand_profiles.ports import (
    LockedFieldError,
    ProfileFields,
    ProfileRefusedError,
    StaleVersionError,
)
from dotmac_brand_profiles.service import (
    UpsertTenantProfileCommand,
    list_versions,
    restore_tenant_profile_version,
    upsert_tenant_profile,
)
from dotmac_brand_profiles.words import default_words, words_for

READ: Final = "brand_profiles.read"
MANAGE: Final = "brand_profiles.manage"
#: Putting a draft or an earlier version in force.
PUBLISH: Final = "brand_profiles.publish"
KEY: Final = "brand"
CODE: Final = "brand_profiles.version"
ENTITY: Final = "brand_profile"

#: A picture is judged by its content in the files module; this is the first,
#: cheap size check.
MAX_UPLOAD_BYTES: Final = 2 * 1024 * 1024
ACCEPT: Final = "image/png,image/jpeg,image/webp"

#: ``(column, word, long)`` in page order.
_TEXTS: Final = (
    ("legal_name", "legal_name", False),
    ("legal_address", "legal_address", True),
    ("tax_number", "tax_number", False),
    ("support_email", "support_email", False),
    ("support_phone", "support_phone", False),
    ("support_url", "support_url", False),
    ("sender_name", "sender_name", False),
    ("sender_email", "sender_email", False),
    ("display_name", "display_name", False),
    ("product_name", "product_name", False),
    ("tagline", "tagline", False),
    ("primary_hex", "primary_color", False),
    ("accent_hex", "accent_color", False),
)
_WORD_OF: Final = {
    **{column: word for column, word, _ in _TEXTS},
    **{column: slot for slot, column in pages.FILE_FIELDS.items()},
    "reason": "reason",
}
_SLOT_OF: Final = {column: slot for slot, column in pages.FILE_FIELDS.items()}


def _ours(tenant_id: UUID, record_id: UUID) -> None:
    if record_id != tenant_id:
        raise NotFoundError("Not found")


def draft_of(db: Session, tenant_id: UUID) -> BrandProfileDraft | None:
    return db.execute(
        select(BrandProfileDraft).where(BrandProfileDraft.tenant_id == tenant_id)
    ).scalar_one_or_none()


def _values(row: object) -> dict[str, str]:
    """A draft's or a version's values as the boxes hold them."""
    out: dict[str, str] = {}
    for column in _WORD_OF:
        held = getattr(row, column, None)
        if column == "legal_address":
            out[column] = pages.address_text(held)
        else:
            out[column] = "" if held is None else str(held)
    return out


def _now(db: Session, tenant_id: UUID) -> dict[str, str]:
    values = pages.current_state(db, tenant_id).values
    return {**_values(type("Held", (), dict(values))()), "reason": ""}


def _start(db: Session, tenant_id: UUID, record_id: UUID) -> Mapping[str, str]:
    _ours(tenant_id, record_id)
    draft = draft_of(db, tenant_id)
    return _values(draft) if draft is not None else _now(db, tenant_id)


def _versions(db: Session, tenant_id: UUID, record_id: UUID) -> list[Version]:
    _ours(tenant_id, record_id)
    state = pages.current_state(db, tenant_id)
    rows: list[BrandProfileVersion] = (
        list_versions(db, tenant_id=tenant_id, profile_id=state.profile_id)
        if state.profile_id is not None
        else []
    )
    draft = draft_of(db, tenant_id)
    ids: dict[str, UUID] = {}
    for raw in [r.saved_by for r in rows] + ([draft.saved_by] if draft else []):
        try:
            ids[raw] = UUID(raw)
        except ValueError:
            continue
    held = db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == tenant_id, Party.id.in_(set(ids.values()))
        )
    )
    names = {row.id: row.display_name for row in held}

    def shown(who: str, reason: str | None, state_: str) -> tuple[tuple[str, str], ...]:
        # a person's name, never their id
        by = names.get(ids[who], "") if who in ids else who
        return (("saved_by", by), ("reason", reason or ""), ("status", state_))

    found = [
        Version(
            number=row.version,
            values=_values(row),
            published=True,
            current=row.version == state.version,
            saved_at=row.started_at,
            shown=shown(row.saved_by, row.reason, row.status),
        )
        for row in rows
    ]
    if draft is None:
        return found
    return [
        Version(
            number=state.version + 1,
            values=_values(draft),
            published=False,
            current=False,
            saved_at=draft.saved_at,
            shown=shown(draft.saved_by, draft.reason, "draft"),
        ),
        *found,
    ]


def problems(
    values: Mapping[str, str], state: pages.PageState
) -> tuple[dict[str, str], dict[str, object]]:
    """Field to word id, and the words' numbers: what may not be saved."""
    errors = pages.check_colours(values)
    text_errors, detail = pages.check_texts(values)
    errors.update(text_errors)
    if not values.get("display_name", "").strip():
        errors["display_name"] = "name_required"
    name = values.get("legal_name", "").strip()
    address = pages.address_from_text(values.get("legal_address", ""))
    if address and (
        len(address) > pages.MAX_ADDRESS_LINES
        or any(len(v) > pages.MAX_ADDRESS_LINE_LENGTH for v in address.values())
    ):
        errors["legal_address"] = "refused"
    elif address and any(
        any(ord(c) < 32 or ord(c) == 127 for c in v) for v in address.values()
    ):
        errors["legal_address"] = "single_line"
    if bool(name) != bool(address):
        errors.setdefault("legal_name" if not name else "legal_address", "legal_pair")
    elif not name and state.values.get("legal_name"):
        # an existing legal identity is changed, never silently blanked
        errors["legal_name"] = "legal_pair"
    return errors, detail


def _said(
    errors: Mapping[str, str], detail: Mapping[str, object], words: Mapping[str, str]
) -> str:
    out = []
    for column, code in errors.items():
        text = words.get(code, words["refused"])
        try:
            text = text.format(**detail)
        except (KeyError, IndexError, ValueError):
            pass  # a rename may not drop a placeholder; show the text as it is
        out.append(f"{words.get(_WORD_OF.get(column, column), column)}: {text}")
    return " ".join(out)


def _save(
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    number: int | None,
    values: Mapping[str, str],
    person: UUID,
) -> tuple[int, str]:
    _ours(tenant_id, record_id)
    _hold(db, tenant_id, record_id)
    state = pages.current_state(db, tenant_id)
    draft = draft_of(db, tenant_id)
    if number is not None and (draft is None or number != state.version + 1):
        raise ConflictError(default_words()["refused"])
    base = _values(draft) if draft is not None else _now(db, tenant_id)
    merged = {**base, **values}
    errors, detail = problems(merged, state)
    if errors:
        raise BadRequestError(_said(errors, detail, default_words()))
    if draft is None:
        draft = BrandProfileDraft(tenant_id=tenant_id)
        db.add(draft)
    for column in _WORD_OF:
        value: Any = merged.get(column, "").strip() or None
        if column == "legal_address":
            value = pages.address_from_text(merged.get(column, ""))
        setattr(draft, column, value)
    draft.based_on = state.version
    draft.saved_by = str(person)
    draft.saved_at = datetime.now(UTC)
    db.flush()
    return state.version + 1, str(draft.id)


def _refusal(error: Exception) -> ConflictError:
    words = default_words()
    if isinstance(error, StaleVersionError):
        return ConflictError(words["stale"].format(current=error.current))
    if isinstance(error, LockedFieldError):
        return ConflictError(
            f"{words.get(_WORD_OF.get(error.field, ''), error.field)}: "
            + words["locked"].format(level=error.level)
        )
    return ConflictError(words["refused"])


def _publish(
    db: Session, tenant_id: UUID, record_id: UUID, number: int, person: UUID
) -> tuple[str, Mapping[str, object]]:
    _ours(tenant_id, record_id)
    state = pages.current_state(db, tenant_id)
    draft = draft_of(db, tenant_id)
    if draft is None or number != state.version + 1:
        raise ConflictError(default_words()["refused"])
    if draft.based_on != state.version:
        raise _refusal(
            StaleVersionError(expected=draft.based_on, current=state.version)
        )
    given: dict[str, Any] = {}
    clear: list[str] = []
    for column in _WORD_OF:
        if column == "reason":
            continue
        value = getattr(draft, column)
        if value:
            given[column] = value
        elif state.values.get(column) and column != "legal_address":
            clear.append(column)
    try:
        profile_id = upsert_tenant_profile(
            db,
            UpsertTenantProfileCommand(
                command_id=uuid.uuid4().hex,
                tenant_id=tenant_id,
                scope_type=pages.TENANT_LEVEL,
                scope_id=None,
                profile_code=pages.PRIMARY_PROFILE_CODE,
                fields=ProfileFields(**given),
                clear_fields=tuple(clear),
                lock=state.locks,  # publishing keeps the organisation's locks
                saved_by=str(person),
                expected_version=draft.based_on if state.profile_id else None,
                reason=draft.reason,
                activate_on_create=True,
            ),
        )
    except (StaleVersionError, ProfileRefusedError, ValueError) as error:
        raise _refusal(error) from None
    db.execute(
        delete(BrandProfileDraft).where(BrandProfileDraft.tenant_id == tenant_id)
    )
    return str(profile_id), {}


def _go_back(
    db: Session, tenant_id: UUID, record_id: UUID, number: int, person: UUID
) -> tuple[str, Mapping[str, object]]:
    _ours(tenant_id, record_id)
    state = pages.current_state(db, tenant_id)
    if state.profile_id is None:
        raise ConflictError(default_words()["refused"])
    try:
        restore_tenant_profile_version(
            db,
            command_id=uuid.uuid4().hex,
            tenant_id=tenant_id,
            profile_id=state.profile_id,
            version=number,
            expected_version=state.version,
            saved_by=str(person),
        )
    except (StaleVersionError, ProfileRefusedError, ValueError) as error:
        raise _refusal(error) from None
    return str(state.profile_id), {}


def _hold(db: Session, tenant_id: UUID, record_id: UUID) -> None:
    """Lock the head and the draft: saving and publishing wait for each other.
    With neither yet, the one-draft-per-organisation rule of the table decides."""
    db.execute(
        select(BrandProfile.id)
        .where(
            BrandProfile.tenant_id == tenant_id,
            BrandProfile.profile_code == pages.PRIMARY_PROFILE_CODE,
        )
        .with_for_update()
    )
    db.execute(
        select(BrandProfileDraft.id)
        .where(BrandProfileDraft.tenant_id == tenant_id)
        .with_for_update()
    )


def _number_holding(db: Session, tenant_id: UUID, column: str, ref: str) -> int | None:
    return next(
        (
            v.number
            for v in _versions(db, tenant_id, tenant_id)
            if v.values.get(column) == ref
        ),
        None,
    )


def _draw(
    db: Session, tenant_id: UUID, record_id: UUID, values: Mapping[str, str]
) -> Drawn:
    _ours(tenant_id, record_id)
    words = default_words()
    # what is wrong with these values by themselves; saving also compares them
    # with what is in force
    errors, detail = problems(
        {"display_name": "x", **values}, pages.PageState(None, 0, None, {}, ())
    )
    parts = [
        (_WORD_OF[column], values[column])
        for column in ("display_name", "tagline", "primary_hex", "accent_hex")
        if values.get(column) and column not in errors
    ]
    primary = values.get("primary_hex", "")
    if primary and not ({"primary_hex", "accent_hex"} & set(errors)):
        try:
            readable = project_stylesheet(
                primary, values.get("accent_hex") or None
            ).readable
        except ValueError:
            errors["accent_hex"] = "color_invalid"
        else:
            parts.append(
                (
                    "section_colours",
                    words["contrast_ok" if readable else "contrast_poor"],
                )
            )
    images = []
    for slot, column in pages.FILE_FIELDS.items():
        ref = values.get(column)
        number = _number_holding(db, tenant_id, column, ref) if ref else None
        if number is not None:
            images.append(
                (slot, "picture", {KEY: tenant_id, "slot": slot, "number": number})
            )
    return Drawn(
        parts=tuple(parts),
        images=tuple(images),
        problem=_said(errors, detail, words),
    )


def reference_of(db: Session, tenant_id: UUID, slot: str, number: int) -> str | None:
    """The stored picture a version or the draft holds; never taken from a
    request."""
    column = pages.FILE_FIELDS.get(slot)
    for version in _versions(db, tenant_id, tenant_id):
        if column and version.number == number:
            return version.values.get(column) or None
    return None


def binding_of(request: Request) -> Any | None:
    return getattr(request.app.state, "brand_files", None)


def _store(
    request: Request,
    db: Session,
    tenant_id: UUID,
    filename: str,
    media_type: str,
    content: bytes,
) -> str:
    binding = binding_of(request)
    if binding is None:
        raise BadRequestError(default_words()["file_unavailable"])
    try:
        with db.begin_nested():
            stored = binding.files.save(
                db,
                scope=binding.scope_for(tenant_id),
                filename=filename,
                media_type=media_type,
                chunks=[content],
            )
    except Exception:
        raise BadRequestError(default_words()["file_type"]) from None
    return str(stored)


_PICTURE: Final = FileInput(
    accept=ACCEPT,
    max_bytes=MAX_UPLOAD_BYTES,
    store=_store,
    offered=lambda request: binding_of(request) is not None,
)


def _heading(db: Session, tenant_id: UUID, record_id: UUID) -> Heading:
    _ours(tenant_id, record_id)
    now = _now(db, tenant_id)
    draft = draft_of(db, tenant_id)
    return Heading(
        name="branding_title",
        facts=tuple((_WORD_OF[column], now[column]) for column, _, _ in _TEXTS),
        buttons=(("discard_draft", "discard_draft", {}),) if draft else (),
        alert="restore_kept",
    )


def words_of(request: Request, db: Session, tenant_id: UUID) -> dict[str, str]:
    registry = getattr(request.app.state, "wording_registry", None)
    return words_for(registry, db, tenant_id)


def _worded(request: Request, db: Session, tenant_id: UUID, label: str) -> str:
    return words_of(request, db, tenant_id).get(label, label)


VERSIONED: Final = Versioned(
    code=CODE,
    entity=ENTITY,
    key=KEY,
    nav="settings",
    back=None,
    read=READ,
    change=MANAGE,
    publish=PUBLISH,
    fields=(
        *(ContentField(column, word, long=long) for column, word, long in _TEXTS),
        *(
            ContentField(column, slot, file=_PICTURE)
            for slot, column in pages.FILE_FIELDS.items()
        ),
        ContentField("reason", "reason"),
    ),
    heading=_heading,
    versions=_versions,
    save=_save,
    publish_it=_publish,
    go_back=_go_back,
    draw=_draw,
    hold=_hold,
    start=_start,
    worded=_worded,
)

__all__ = [
    "MANAGE",
    "PUBLISH",
    "READ",
    "VERSIONED",
    "binding_of",
    "draft_of",
    "problems",
    "reference_of",
]
