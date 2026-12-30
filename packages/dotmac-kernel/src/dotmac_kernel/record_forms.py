"""Answering a declared questionnaire about a record. Forms installs the road;
without it nothing is asked."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ListContext


@dataclass(frozen=True, slots=True)
class FormQuestion:
    key: str
    label: str
    #: "text", "long", "number", "date", "choice", "multi" or "yesno".
    type: str
    required: bool
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class RecordFormsRoad:
    #: ``questions(code) -> (name, questions)``; ``None``: none that a page
    #: can draw.
    questions: Callable[[str], tuple[str, tuple[FormQuestion, ...]] | None]
    #: ``answered(ctx, code, subject)``.
    answered: Callable[[ListContext, str, str], bool]
    #: ``submit(ctx, code, subject, answers, key, person_id)``; refusals are
    #: ``ConflictError`` in words.
    submit: Callable[
        [ListContext, str, str, Mapping[str, Sequence[str]], str, UUID], None
    ]
    #: ``sent(ctx, key)``: a submission under this key is saved.
    sent: Callable[[ListContext, str], bool]
    #: ``listed()``: ``(code, name)`` of those a page can draw.
    listed: Callable[[], tuple[tuple[str, str], ...]]


_ROAD: list[RecordFormsRoad] = []


def install_record_forms(road: RecordFormsRoad) -> None:
    _ROAD[:] = [road]


def record_forms_road() -> RecordFormsRoad | None:
    return _ROAD[0] if _ROAD else None


_NAMES_ONE: Final = "dotmac_questionnaire"


def chosen_questionnaire(model: Any, column: str) -> None:
    """``column`` of ``model`` names a questionnaire: its box is chosen from the
    declared ones, never typed. The owner's check refuses any other on every
    road (:func:`questionnaire_exists`)."""
    model.__table__.c[column].info[_NAMES_ONE] = True


def names_a_questionnaire(column: Any) -> bool:
    return bool(column.info.get(_NAMES_ONE))


def questionnaire_exists(code: str) -> bool:
    road = record_forms_road()
    return road is not None and road.questions(code) is not None


@dataclass(frozen=True)
class QuestionnaireChoices:
    """The box of such a field (``lists.RecordOptions``). What a record already
    holds stays among its choices, so saving another field doesn't drop it."""

    model: Any
    column: str
    held: str = ""

    def __call__(self, ctx: ListContext) -> tuple[tuple[str, str], ...]:
        road = record_forms_road()
        found = () if road is None else road.listed()
        if self.held and self.held not in {code for code, _ in found}:
            found = (*found, (self.held, f"{self.held} (no such questionnaire)"))
        return found

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> tuple[tuple[str, str], ...]:
        return tuple(pair for pair in self(ctx) if pair[0] in values)

    def find(self, ctx: ListContext, words: str) -> tuple[tuple[str, str], ...]:
        wanted = words.casefold()
        return tuple(pair for pair in self(ctx) if wanted in pair[1].casefold())

    def more(self, ctx: ListContext) -> bool:
        return False

    def for_record(self, ctx: ListContext, record_id: str) -> QuestionnaireChoices:
        row = ctx.db.get(self.model, UUID(record_id))
        if row is None or row.tenant_id != ctx.tenant_id:
            return self
        return replace(self, held=str(getattr(row, self.column) or ""))


__all__ = [
    "FormQuestion",
    "QuestionnaireChoices",
    "RecordFormsRoad",
    "chosen_questionnaire",
    "install_record_forms",
    "names_a_questionnaire",
    "questionnaire_exists",
    "record_forms_road",
]
