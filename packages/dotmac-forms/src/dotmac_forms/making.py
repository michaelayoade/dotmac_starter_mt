"""Making and changing a form on its own record: its name, its questions, and
publishing them.

A published version never changes, so nothing moves under whoever is filling a
form in: a change goes into a draft copied from the published one, and an open
form keeps the version it was opened with until it is taken offline and opened
again. Nothing here opens a form; "New public form" alone does."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_forms.contracts import (
    FieldDefinition,
    FieldType,
    FormDefinition,
    OptionDefinition,
    SectionDefinition,
)
from dotmac_forms.link_codes import ADVERT, CAMPAIGN, PAGE
from dotmac_forms.models import (
    Form,
    FormField,
    FormFieldOption,
    FormOpening,
    FormSection,
    FormVersion,
)
from dotmac_forms.openings import FILE_KINDS, OPEN_RIGHT, OpeningStatus
from dotmac_forms.service import (
    CHOICE_TYPES,
    add_field,
    add_option,
    add_section,
    create_draft_version,
    create_form,
    publish_version,
    remove_field,
)

#: The names under which the modules that take a form read its answers.
KNOWN_ANSWERS: Final = ("name", "email", "phone", "message")
_SECTION: Final = ("questions", "Your details")
#: The kinds of question each of them can be read from.
_READ_FROM: Final = {
    "name": (FieldType.TEXT,),
    "email": (FieldType.EMAIL, FieldType.TEXT),
    "phone": (FieldType.PHONE, FieldType.TEXT),
    "message": (FieldType.TEXT, FieldType.LONG_TEXT),
}
#: Names the public page sends itself: never a question's by its words.
_PAGE_NAMES: Final = ("submission_key", CAMPAIGN, ADVERT, PAGE)

_GONE = T("forms.refused.form_gone", "This record was not found.")
_NOT_OURS = T(
    "forms.refused.declared",
    "This form belongs to another part of the application, which keeps its questions.",
)
_RETIRED = T("forms.refused.retired", "This form is retired. Bring it back first.")
_TAKEN = T("forms.refused.asked", "The form asks this already.")
_CHOICES = T(
    "forms.refused.choices",
    "A choice question needs its choices, one on each line.",
)
_NO_SUCH = T(
    "forms.refused.no_question", "No question with these words is in the form."
)
_READ_AS = T(
    "forms.refused.read_as",
    "This kind of answer cannot be read as that.",
)
_EMPTY = T("forms.refused.empty", "Add a question first.")
_UNCHANGED = T("forms.refused.unchanged", "Nothing has changed since it was published.")
_NOT_OPEN = T("forms.refused.not_open", "This form is not open to the public.")

#: What any change to a form may be refused with.
REFUSALS: Final = (_GONE, _NOT_OURS, _RETIRED)

_KINDS: Final = tuple(
    (
        one.value,
        T(f"forms.question.kind.{one.value}", one.value.replace("_", " ").capitalize()),
    )
    for one in FieldType
    if one not in FILE_KINDS
)
_KNOWN: Final = tuple(
    (one, T(f"forms.question.answers.{one}", one.capitalize())) for one in KNOWN_ANSWERS
)


def _own_form(ctx: ListContext, record_id: UUID) -> Form:
    """The form a person made here, locked, so two changes queue."""
    form = ctx.db.get(Form, record_id, with_for_update=True)
    if form is None or form.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    if form.owner_ref is not None:
        raise ActionRefused(_NOT_OURS)
    if form.retired_on is not None:
        raise ActionRefused(_RETIRED)
    return form


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return create_form(
        ctx.db,
        tenant_id=ctx.tenant_id,
        definition=FormDefinition(
            name=str(values.get("name") or ""), form_type="public_form"
        ),
        created_at=ctx.now,
    ).id


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The name only. An open form keeps the name it was opened with."""
    form = _own_form(ctx, record_id)
    if "name" in values:
        form.name = str(values["name"] or "").strip()
        ctx.db.flush()


def _latest_draft(db: Session, tenant_id: UUID, form: Form) -> FormVersion | None:
    """The draft newer than what is published, if a change waits."""
    published = (
        None
        if form.published_version_id is None
        else db.get(FormVersion, form.published_version_id)
    )
    return db.scalar(
        select(FormVersion)
        .where(
            FormVersion.tenant_id == tenant_id,
            FormVersion.form_id == form.id,
            FormVersion.status == "draft",
            FormVersion.version_number
            > (0 if published is None else published.version_number),
        )
        .order_by(FormVersion.version_number.desc())
        .limit(1)
    )


def _sections(db: Session, tenant_id: UUID, version_id: UUID) -> list[FormSection]:
    return list(
        db.scalars(
            select(FormSection)
            .where(
                FormSection.tenant_id == tenant_id,
                FormSection.version_id == version_id,
            )
            .order_by(FormSection.position, FormSection.key)
        )
    )


def _fields(db: Session, tenant_id: UUID, version_id: UUID) -> list[FormField]:
    return list(
        db.scalars(
            select(FormField)
            .where(FormField.tenant_id == tenant_id, FormField.version_id == version_id)
            .order_by(FormField.position, FormField.key)
        )
    )


def _options(db: Session, tenant_id: UUID, field_id: UUID) -> Iterable[FormFieldOption]:
    return db.scalars(
        select(FormFieldOption)
        .where(
            FormFieldOption.tenant_id == tenant_id,
            FormFieldOption.field_id == field_id,
            FormFieldOption.active.is_(True),
        )
        .order_by(FormFieldOption.position)
    )


def _draft_of(ctx: ListContext, form: Form) -> FormVersion:
    """The draft a change goes into: the waiting one, else a new one holding
    what is published."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if (draft := _latest_draft(db, tenant_id, form)) is not None:
        return draft
    draft = create_draft_version(
        db, tenant_id=tenant_id, form_id=form.id, created_at=ctx.now
    )
    if form.published_version_id is None:
        return draft
    fields = _fields(db, tenant_id, form.published_version_id)
    for section in _sections(db, tenant_id, form.published_version_id):
        made = add_section(
            db,
            tenant_id=tenant_id,
            version_id=draft.id,
            definition=SectionDefinition(
                section.key, section.title, section.position, section.description
            ),
        )
        for held in (x for x in fields if x.section_id == section.id):
            field = add_field(
                db,
                tenant_id=tenant_id,
                version_id=draft.id,
                definition=FieldDefinition(
                    section_id=made.id,
                    key=held.key,
                    label=held.label,
                    field_type=FieldType(held.field_type),
                    position=held.position,
                    required=held.required,
                    help_text=held.help_text,
                    settings=tuple(held.settings.items()),  # type: ignore[arg-type]
                    validation=tuple(held.validation.items()),  # type: ignore[arg-type]
                ),
            )
            for option in _options(db, tenant_id, held.id):
                add_option(
                    db,
                    tenant_id=tenant_id,
                    field_id=field.id,
                    definition=OptionDefinition(
                        option.value, option.label, option.position
                    ),
                )
    return draft


def _key(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:70]
    if not base or not base[0].isalpha():
        base = f"q_{base}".rstrip("_")
    key, number = base, 1
    # a name the taking modules read is only ever given by choosing it
    while key in taken or key in KNOWN_ANSWERS or key in _PAGE_NAMES:
        number += 1
        key = f"{base}_{number}"
    return key


def add_question(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    form = _own_form(ctx, record_id)
    label = str(values.get("label") or "").strip()[:240]
    kind = FieldType(str(values.get("kind") or ""))
    if kind in FILE_KINDS:
        raise ActionRefused(_NO_SUCH)
    choices = list(
        dict.fromkeys(
            line.strip()[:160]
            for line in str(values.get("choices") or "").splitlines()
            if line.strip()
        )
    )
    if kind in CHOICE_TYPES and not choices:
        raise ActionRefused(_CHOICES)
    known = str(values.get("answers") or "")
    if known and known not in KNOWN_ANSWERS:
        raise ActionRefused(_NO_SUCH)
    if known and kind not in _READ_FROM[known]:
        raise ActionRefused(_READ_AS)
    draft = _draft_of(ctx, form)
    fields = _fields(ctx.db, ctx.tenant_id, draft.id)
    taken = {x.key for x in fields}
    if known in taken or label.casefold() in {x.label.casefold() for x in fields}:
        raise ActionRefused(_TAKEN)
    sections = _sections(ctx.db, ctx.tenant_id, draft.id)
    section = (
        sections[-1]
        if sections
        else add_section(
            ctx.db,
            tenant_id=ctx.tenant_id,
            version_id=draft.id,
            definition=SectionDefinition(*_SECTION, 0),
        )
    )
    field = add_field(
        ctx.db,
        tenant_id=ctx.tenant_id,
        version_id=draft.id,
        definition=FieldDefinition(
            section_id=section.id,
            key=known or _key(label, taken),
            label=label,
            field_type=kind,
            position=1
            + max(
                (x.position for x in fields if x.section_id == section.id), default=-1
            ),
            required=str(values.get("required") or "").lower() in ("true", "on", "1"),
        ),
    )
    if kind in CHOICE_TYPES:
        for position, word in enumerate(choices):
            add_option(
                ctx.db,
                tenant_id=ctx.tenant_id,
                field_id=field.id,
                definition=OptionDefinition(word, word, position),
            )


def remove_question(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    form = _own_form(ctx, record_id)
    said = str(values.get("label") or "").strip().casefold()
    draft = _latest_draft(ctx.db, ctx.tenant_id, form)
    shown = draft.id if draft is not None else form.published_version_id
    if shown is None or said not in {
        x.label.casefold() for x in _fields(ctx.db, ctx.tenant_id, shown)
    }:
        raise ActionRefused(_NO_SUCH)
    draft = _draft_of(ctx, form)
    for field in _fields(ctx.db, ctx.tenant_id, draft.id):
        if field.label.casefold() == said:
            remove_field(ctx.db, tenant_id=ctx.tenant_id, field_id=field.id)


def publish(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    form = _own_form(ctx, record_id)
    draft = _latest_draft(ctx.db, ctx.tenant_id, form)
    if draft is None:
        raise ActionRefused(_EMPTY if form.published_version_id is None else _UNCHANGED)
    if not _fields(ctx.db, ctx.tenant_id, draft.id):
        raise ActionRefused(_EMPTY)
    publish_version(
        ctx.db, tenant_id=ctx.tenant_id, version_id=draft.id, published_at=ctx.now
    )


def take_offline(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Closes the form's opening by that record's own action. Any form: what is
    open can always be shut."""
    open_ones = ctx.db.scalars(
        select(FormOpening.id).where(
            FormOpening.tenant_id == ctx.tenant_id,
            FormOpening.form_id == record_id,
            FormOpening.status == OpeningStatus.OPEN.value,
        )
    ).all()
    if not open_ones:
        raise ActionRefused(_NOT_OPEN)
    for opening in open_ones:
        carry_out(
            ctx, FormOpening, "close", opening, key=Key("form", f"offline:{opening}")
        )


_EDIT: Final = "forms.form.change"

ACTIONS: Final = (
    action(
        "add_question",
        T("forms.form.add_question", "Add a question"),
        _EDIT,
        add_question,
        ask=(
            ActionField(
                "label",
                T("forms.question.label", "Question"),
                required=True,
                max_length=240,
            ),
            ActionField(
                "kind",
                T("forms.question.kind", "Kind of answer"),
                "select",
                True,
                _KINDS,
            ),
            ActionField("required", T("forms.question.required", "Needed"), "checkbox"),
            ActionField(
                "choices",
                T("forms.question.choices", "Choices, one on each line"),
                "textarea",
                max_length=4000,
            ),
            ActionField(
                "answers",
                T("forms.question.answers", "Read as"),
                "select",
                False,
                _KNOWN,
            ),
        ),
        refusals=(*REFUSALS, _TAKEN, _CHOICES, _NO_SUCH, _READ_AS),
    ),
    action(
        "remove_question",
        T("forms.form.remove_question", "Remove a question"),
        _EDIT,
        remove_question,
        ask=(
            ActionField(
                "label",
                T("forms.question.label", "Question"),
                required=True,
                max_length=240,
            ),
        ),
        refusals=(*REFUSALS, _NO_SUCH),
    ),
    action(
        "publish",
        T("forms.form.publish", "Publish"),
        _EDIT,
        publish,
        confirm=T(
            "forms.form.publish.effect",
            "These questions are used the next time the form is opened to the public",
        ),
        refusals=(*REFUSALS, _EMPTY, _UNCHANGED),
    ),
    action(
        "take_offline",
        T("forms.form.take_offline", "Take offline"),
        OPEN_RIGHT,
        take_offline,
        confirm=T(
            "forms.form.take_offline.effect", "Nobody outside can fill it in any more"
        ),
        refusals=(_NOT_OPEN,),
    ),
)


def _forms(db: Session, tenant_id: UUID, ids: Iterable[UUID]) -> Iterable[Form]:
    return db.scalars(
        select(Form).where(Form.tenant_id == tenant_id, Form.id.in_(list(ids)))
    )


def _said(db: Session, tenant_id: UUID, version_id: UUID) -> str:
    """The questions of one version; a star marks a needed one."""
    return ", ".join(
        f"{x.label}*" if x.required else x.label
        for x in _fields(db, tenant_id, version_id)
    )


def asks_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    """What is published: what opening the form to the public would ask."""
    return {
        form.id: _said(db, scope.tenant_id, form.published_version_id)
        for form in _forms(db, scope.tenant_id, ids)
        if form.published_version_id is not None
    }


def asks_next_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    """What it would ask after publishing, only while a change waits."""
    found: dict[UUID, str] = {}
    for form in _forms(db, scope.tenant_id, ids):
        if (draft := _latest_draft(db, scope.tenant_id, form)) is not None:
            found[form.id] = _said(db, scope.tenant_id, draft.id)
    return found


def _state_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    found: dict[UUID, str] = {}
    for form in _forms(db, scope.tenant_id, ids):
        said = []
        if form.published_version_id is None:
            said.append("Not published")
        elif _latest_draft(db, scope.tenant_id, form) is not None:
            said.append("Changes not published")
        else:
            said.append("Published")
        opened = db.scalar(
            select(FormOpening.form_version_id).where(
                FormOpening.tenant_id == scope.tenant_id,
                FormOpening.form_id == form.id,
                FormOpening.status == OpeningStatus.OPEN.value,
            )
        )
        if opened is not None:
            said.append(
                "open to the public"
                if opened == form.published_version_id
                else "open to the public with an earlier version"
            )
        found[form.id] = ", ".join(said)
    return found


COMPUTED: Final[tuple[Any, ...]] = (
    computed("asks", "Asks", asks_column),
    computed("asks_next", "Asks after publishing", asks_next_column),
    computed("publishing", "Publishing", _state_column),
)

__all__ = [
    "ACTIONS",
    "COMPUTED",
    "KNOWN_ANSWERS",
    "REFUSALS",
    "add_question",
    "asks_column",
    "asks_next_column",
    "change",
    "create",
    "publish",
    "remove_question",
    "take_offline",
]
