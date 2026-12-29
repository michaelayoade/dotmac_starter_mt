"""A survey's questions in the shared questionnaire (Forms). Publishing a
survey publishes a version there; it is never changed, and each answer says
which version it answered. The survey's own column stays the draft."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_forms import (
    FieldType,
    Question,
    Questionnaire,
    Section,
    publish_questionnaire,
)
from sqlalchemy.orm import Session

#: Forms' own lengths; a longer text is cut in the record kept there.
_LABEL, _OPTION = 240, 160


def _options(values: Sequence[str]) -> tuple[tuple[str, str], ...]:
    seen = dict.fromkeys(value[:_OPTION] for value in values)
    return tuple((value, value) for value in seen)


def questionnaire_of(
    survey_id: UUID, name: str, rows: Sequence[Mapping[str, Any]]
) -> Questionnaire:
    """``rows`` as the survey keeps them: key, type, label, required, options."""
    questions: list[Question] = []
    keys: set[str] = set()
    for place, row in enumerate(rows):
        key = str(row["key"]).lower().replace("-", "_")[:70]
        if key in keys:
            key = f"{key}_{place}"
        keys.add(key)
        label = str(row["label"])[:_LABEL]
        required = bool(row.get("required", True))
        kind = str(row["type"])
        if kind == "free_text":
            questions.append(Question(key, label, FieldType.LONG_TEXT, required))
            continue
        if kind == "rating":
            values: Sequence[str] = [str(n) for n in range(1, 6)]
        elif kind == "nps":
            values = [str(n) for n in range(0, 11)]
        else:
            values = [str(value) for value in row.get("options") or ()]
        questions.append(
            Question(key, label, FieldType.SINGLE_CHOICE, required, _options(values))
        )
    return Questionnaire(
        f"survey_{survey_id.hex}",
        name[:200],
        (Section("questions", name[:200], tuple(questions)),),
    )


def publish(
    db: Session,
    *,
    tenant_id: UUID,
    survey_id: UUID,
    name: str,
    rows: Sequence[Mapping[str, Any]],
    now: datetime,
) -> UUID:
    return publish_questionnaire(
        db,
        tenant_id=tenant_id,
        questionnaire=questionnaire_of(survey_id, name, rows),
        now=now,
    )


__all__ = ["publish", "questionnaire_of"]
