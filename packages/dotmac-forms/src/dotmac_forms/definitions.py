"""A questionnaire a module declares, kept in the Forms tables like one a person
made: publishing it again changes nothing, a changed declaration becomes a new
version, and answers already given stay with the version they answered."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_forms.contracts import (
    FieldDefinition,
    FieldType,
    FormDefinition,
    OptionDefinition,
    SectionDefinition,
    fingerprint,
    key,
    required,
)
from dotmac_forms.models import Form, FormVersion
from dotmac_forms.service import (
    add_field,
    add_option,
    add_section,
    create_draft_version,
    create_form,
    publish_version,
)


@dataclass(frozen=True, slots=True)
class Question:
    key: str
    label: str
    type: FieldType = FieldType.TEXT
    required: bool = False
    #: ``(value, label)`` of a choice question.
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Section:
    key: str
    title: str
    questions: tuple[Question, ...]


@dataclass(frozen=True, slots=True)
class Questionnaire:
    code: str
    name: str
    sections: tuple[Section, ...]

    def __post_init__(self) -> None:
        key("questionnaire code", self.code)
        required("name", self.name, 200)
        names = [q.key for s in self.sections for q in s.questions]
        if not names or len(names) != len(set(names)):
            raise ValueError(f"{self.code}: questions, each named once")


_declared: dict[str, Questionnaire] = {}


def declare_questionnaire(questionnaire: Questionnaire) -> None:
    if _declared.setdefault(questionnaire.code, questionnaire) != questionnaire:
        raise ValueError(f"{questionnaire.code}: declared twice, differently")


def declared_questionnaires() -> tuple[Questionnaire, ...]:
    return tuple(_declared.values())


def publish_questionnaire(
    db: Session, *, tenant_id: UUID, questionnaire: Questionnaire, now: datetime
) -> UUID:
    """The id of the published version that says what the declaration says,
    making it if there is none. The caller's transaction saves."""
    declared, code = questionnaire, questionnaire.code
    wanted = fingerprint(asdict(declared))
    owner = f"definition:{code}"
    if db.get_bind().dialect.name == "postgresql":
        # Two first askers would otherwise make two forms.
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"forms:{tenant_id}:{owner}"},
        )
    form = db.scalar(
        select(Form).where(Form.tenant_id == tenant_id, Form.owner_ref == owner)
    )
    if form is None:
        form = create_form(
            db,
            tenant_id=tenant_id,
            definition=FormDefinition(
                name=declared.name, form_type=code, owner_ref=owner
            ),
            created_at=now,
        )
    elif form.published_version_id is not None:
        current = db.get(FormVersion, form.published_version_id)
        if current is not None and current.settings.get("declaration") == wanted:
            return current.id
    version = create_draft_version(
        db,
        tenant_id=tenant_id,
        form_id=form.id,
        created_at=now,
        settings={"declaration": wanted},
    )
    for position, section in enumerate(declared.sections):
        made = add_section(
            db,
            tenant_id=tenant_id,
            version_id=version.id,
            definition=SectionDefinition(section.key, section.title, position),
        )
        for place, question in enumerate(section.questions):
            field = add_field(
                db,
                tenant_id=tenant_id,
                version_id=version.id,
                definition=FieldDefinition(
                    section_id=made.id,
                    key=question.key,
                    label=question.label,
                    field_type=question.type,
                    position=place,
                    required=question.required,
                ),
            )
            for index, (value, label) in enumerate(question.options):
                add_option(
                    db,
                    tenant_id=tenant_id,
                    field_id=field.id,
                    definition=OptionDefinition(value, label, index),
                )
    publish_version(db, tenant_id=tenant_id, version_id=version.id, published_at=now)
    return version.id


def ensure_questionnaire(
    db: Session, *, tenant_id: UUID, code: str, now: datetime
) -> UUID:
    """The published version of a declared questionnaire."""
    return publish_questionnaire(
        db, tenant_id=tenant_id, questionnaire=_declared[code], now=now
    )


__all__ = [
    "Question",
    "Questionnaire",
    "Section",
    "declare_questionnaire",
    "declared_questionnaires",
    "ensure_questionnaire",
    "publish_questionnaire",
]
