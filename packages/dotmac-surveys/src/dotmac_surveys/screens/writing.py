"""Writing a survey, asking a person by hand, and reading what came back.

Questions stay where surveys keeps them (the draft column; publishing puts a
version in Forms). They change only while the survey is a draft."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.records import Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_surveys.contracts import (
    InvalidSurveyDefinition,
    Question,
    QuestionType,
    SendWhen,
    SurveyConflict,
    SurveyDefinition,
    SurveyStatus,
)
from dotmac_surveys.limits import ANONYMOUS_MINIMUM
from dotmac_surveys.models import Survey, SurveyInvitation, SurveyResponse
from dotmac_surveys.screens import groups
from dotmac_surveys.sending import ask_person
from dotmac_surveys.service import (
    OPEN_SOURCE,
    create_survey,
    questions_of,
    update_draft_survey,
)

REFUSED = {
    "gone": T("surveys.refused.gone", "The survey is not there."),
    "rating": T("surveys.refused.rating", "The rating survey is set up in settings."),
    "draft": T("surveys.refused.draft", "Questions are fixed after publishing."),
    "invalid": T("surveys.refused.invalid", "These values are not valid."),
    "number": T("surveys.refused.number", "There is no question with that number."),
    "not_sent": T(
        "surveys.refused.not_sent",
        "Not sent: no address, asked recently, or the person said no.",
    ),
}
_FIELDS = (
    "name",
    "description",
    "thank_you_message",
    "expires_at",
    "send_when",
    "anonymous",
)


def _survey(ctx: ListContext, record_id: UUID) -> Survey:
    row = ctx.db.get(Survey, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED["gone"])
    if row.purpose != "survey":
        raise ActionRefused(REFUSED["rating"])
    return row


def _definition(
    values: Mapping[str, Any], questions: Sequence[Question], **kept: Any
) -> SurveyDefinition:
    said = {**kept, **{k: values[k] for k in _FIELDS if k in values}}
    said["send_when"] = said.get("send_when") or SendWhen.NEVER.value
    said["anonymous"] = bool(said.get("anonymous"))
    try:
        return SurveyDefinition(questions=tuple(questions), **said)
    except (InvalidSurveyDefinition, TypeError, ValueError) as exc:
        raise ActionRefused(REFUSED["invalid"]) from exc


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    definition = _definition(values, (), created_by_id=ctx.actor.id)
    try:
        return create_survey(ctx.db, tenant_id=ctx.tenant_id, definition=definition).id
    except SurveyConflict as exc:
        raise ActionRefused(REFUSED["invalid"]) from exc


def _save(ctx: ListContext, row: Survey, definition: SurveyDefinition) -> None:
    update_draft_survey(
        ctx.db,
        tenant_id=ctx.tenant_id,
        survey_id=row.id,
        expected=SurveyStatus.DRAFT,
        definition=definition,
    )


def _kept(row: Survey) -> dict[str, Any]:
    return {
        **{name: getattr(row, name) for name in _FIELDS},
        "public_slug": row.public_slug,
        "created_by_id": row.created_by_id,
    }


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """``values`` holds only what the person changed; the definition says which
    fields stay open after publishing."""
    row = _survey(ctx, record_id)
    definition = _definition(values, questions_of(row), **_kept(row))
    if row.status == SurveyStatus.DRAFT.value:
        _save(ctx, row, definition)
        return
    for name in ("name", "description", "thank_you_message", "expires_at"):
        setattr(row, name, getattr(definition, name))
    row.send_when = SendWhen(definition.send_when).value
    ctx.db.flush()


def _draft(ctx: ListContext, record_id: UUID) -> Survey:
    row = _survey(ctx, record_id)
    if row.status != SurveyStatus.DRAFT.value:
        raise ActionRefused(REFUSED["draft"])
    return row


def add_question(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _draft(ctx, record_id)
    held = questions_of(row)
    used = {question.key for question in held}
    number = len(held) + 1
    while f"q{number}" in used:
        number += 1
    try:
        question = Question(
            key=f"q{number}",
            type=QuestionType(str(values["type"])),
            label=str(values["label"]),
            required=bool(values.get("required")),
            options=tuple(
                line.strip()
                for line in str(values.get("options") or "").splitlines()
                if line.strip()
            ),
        )
    except (InvalidSurveyDefinition, ValueError) as exc:
        raise ActionRefused(REFUSED["invalid"]) from exc
    _save(ctx, row, _definition({}, (*held, question), **_kept(row)))


def remove_question(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _draft(ctx, record_id)
    held = list(questions_of(row))
    number = int(values.get("number") or 0)
    if not 1 <= number <= len(held):
        raise ActionRefused(REFUSED["number"])
    del held[number - 1]
    _save(ctx, row, _definition({}, held, **_kept(row)))


def invite(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not app_address(ctx.db, ctx.tenant_id):
        raise ActionRefused(ADDRESS_NOT_SET)
    survey = _survey(ctx, record_id)
    if not ask_person(
        ctx.db,
        tenant_id=ctx.tenant_id,
        survey=survey,
        party_id=UUID(str(values["person"])),
        source="manual",
        event=str(ctx.key or uuid4()),
        at=ctx.now,
    ):
        raise ActionRefused(REFUSED["not_sent"])


def invite_group(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    groups.invite_group(ctx, _survey(ctx, record_id), values)


def is_active(record: Mapping[str, Any]) -> bool:
    return record.get("status") == SurveyStatus.ACTIVE.value


def is_draft(record: Mapping[str, Any]) -> bool:
    return record.get("status") == SurveyStatus.DRAFT.value


def _seen(ctx: ListContext, record_id: str) -> Survey | None:
    row = ctx.db.get(Survey, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return None
    return row


def question_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    row = _seen(ctx, record_id)
    if row is None:
        return ()
    return tuple(
        Entry(
            id=question.key,
            when=row.created_at,
            who="",
            text=f"{number}. {question.label}"
            + (f" ({', '.join(question.options)})" if question.options else ""),
            badge=question.type.value.replace("_", " "),
        )
        for number, question in enumerate(questions_of(row), 1)
    )[offset : offset + limit]


def result_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """A line for each question, then the written answers. Anonymous results are
    shown only when enough people answered, and carry no time of answering."""
    row = _seen(ctx, record_id)
    if row is None:
        return ()
    answers = ctx.db.execute(
        sa.select(SurveyResponse.answers, SurveyResponse.submitted_at)
        .where(
            SurveyResponse.tenant_id == ctx.tenant_id,
            SurveyResponse.survey_id == row.id,
        )
        # by id, so the order of anonymous answers says nothing about who
        .order_by(SurveyResponse.id)
    ).all()
    enough = int(resolve(ctx.db, ANONYMOUS_MINIMUM, tenant_id=ctx.tenant_id))
    # shown once closed only: watched while open, a new answer would be read
    # beside who had just answered
    if row.anonymous and (
        row.status != SurveyStatus.CLOSED.value or len(answers) < enough
    ):
        told = Entry(
            id="few",
            when=row.created_at,
            who="",
            text=f"Shown when the survey is closed, from {enough} answers.",
        )
        return (told,)[offset : offset + limit]
    # who was asked by name; a press on an open link asked nobody
    asked, replied = ctx.db.execute(
        sa.select(
            sa.func.count(SurveyInvitation.id),
            sa.func.count(SurveyInvitation.completed_at),
        ).where(
            SurveyInvitation.tenant_id == ctx.tenant_id,
            SurveyInvitation.survey_id == row.id,
            SurveyInvitation.source_owner != OPEN_SOURCE,
        )
    ).one()
    summary: list[Entry] = [
        Entry(
            id="asked",
            when=row.created_at,
            who="",
            # anonymous: a count of those who answered tells who stayed silent
            text=f"Asked {asked}"
            if row.anonymous
            else f"Asked {asked}, answered {replied} of them; "
            f"{len(answers)} answers in all",
        )
    ]
    written: list[Entry] = []
    for question in questions_of(row):
        given = [
            (str(held[question.key]), at)
            for held, at in answers
            if str(held.get(question.key, "")).strip()
        ]
        said = f"{question.label}: {len(given)} answers"
        # one question of an anonymous survey needs the minimum of its own
        if row.anonymous and len(given) < enough:
            said = f"{question.label}: fewer than {enough} answers"
        elif question.type is QuestionType.FREE_TEXT:
            written.extend(
                Entry(
                    id=f"{question.key}:{place}",
                    when=row.created_at if row.anonymous else at,
                    who="",
                    text=value,
                    badge=question.label[:40],
                )
                for place, (value, at) in enumerate(given)
            )
        elif question.type in (QuestionType.RATING, QuestionType.NPS):
            numbers = [int(value) for value, _ in given if value.isdigit()]
            if numbers:
                said += f", average {sum(numbers) / len(numbers):.1f}"
        else:
            counted = Counter(value for value, _ in given)
            said += "".join(f", {name}: {count}" for name, count in counted.items())
        summary.append(Entry(id=question.key, when=row.created_at, who="", text=said))
    return (summary + written)[offset : offset + limit]


__all__ = [
    "REFUSED",
    "add_question",
    "change",
    "create",
    "invite",
    "invite_group",
    "is_active",
    "is_draft",
    "question_entries",
    "remove_question",
    "result_entries",
]
