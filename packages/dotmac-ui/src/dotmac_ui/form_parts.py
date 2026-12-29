# ruff: noqa: E501
"""Form parts: step indicator, repeatable rows, date range and condition rows.

Drawing and reading only; every word is an argument. Each part works without
script: steps are an ordered list, repeatable rows are ordinary rows plus the
blank rows the server asks for, and a date range is two date fields that the
server checks with ``date_range_valid``. ``form-parts.js`` adds and removes rows,
reorders them, and checks a range as the person types.

Row field names are ``<name>-<index>-<field>`` (ids ``f-<name>-<index>-<field>``).
``read_conditions`` reads them back and refuses a field or operator the host did
not declare, so an advanced filter can never name something undeclared.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from dotmac_ui.components import (
    FILTER_ADVANCED,
    REPEATABLE_ROWS,
    STEP_LIST,
)

STEP_STATES: Final[tuple[str, ...]] = ("done", "current", "upcoming")
STEP_WORD_IDS: Final[tuple[str, ...]] = ("steps", "done", "current", "upcoming")
REPEAT_WORD_IDS: Final[tuple[str, ...]] = (
    "add",
    "remove",
    "move_up",
    "move_down",
    "row_added",
    "row_removed",
    "row_moved",
)
RANGE_WORD_IDS: Final[tuple[str, ...]] = ("from", "to", "range_invalid")
CONDITION_WORD_IDS: Final[tuple[str, ...]] = (
    *REPEAT_WORD_IDS,
    "field",
    "operator",
    "value",
)

MAX_CONDITIONS: Final[int] = 20
_COLUMN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


def _check(words: Mapping[str, str], ids: tuple[str, ...]) -> Mapping[str, str]:
    missing = [w for w in ids if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared words: " + ", ".join(missing))
    return words


def check_step_words(words: Mapping[str, str]) -> Mapping[str, str]:
    return _check(words, STEP_WORD_IDS)


def check_repeat_words(words: Mapping[str, str]) -> Mapping[str, str]:
    return _check(words, REPEAT_WORD_IDS)


def check_range_words(words: Mapping[str, str]) -> Mapping[str, str]:
    return _check(words, RANGE_WORD_IDS)


def check_condition_words(words: Mapping[str, str]) -> Mapping[str, str]:
    return _check(words, CONDITION_WORD_IDS)


def step_state(value: object) -> str:
    """A step's state; anything unknown is upcoming (never claims progress)."""
    return value if isinstance(value, str) and value in STEP_STATES else "upcoming"


def date_range_valid(start: str | None, end: str | None) -> bool:
    """True when both ends are ISO dates in order, or either end is left open.
    An unreadable date is invalid, not open."""
    try:
        a = date.fromisoformat(start) if start else None
        b = date.fromisoformat(end) if end else None
    except ValueError:
        return False
    return a is None or b is None or a <= b


@dataclass(frozen=True, slots=True)
class Condition:
    field: str
    operator: str
    value: str


def read_conditions(
    form: Mapping[str, str],
    name: str,
    *,
    fields: Sequence[str],
    operators: Sequence[str],
) -> tuple[Condition, ...]:
    """Read ``<name>-<i>-field/operator/value`` rows from a submitted form.

    A row with nothing in it is skipped. A row naming a field or operator that
    was not declared, or one with a field but no value, is refused."""
    if not _COLUMN.match(name):
        raise ValueError("a condition group needs a plain name")
    pattern = re.compile(rf"^{re.escape(name)}-(\d+)-(field|operator|value)$")
    indexes = sorted({int(m.group(1)) for k in form if (m := pattern.match(k))})
    out: list[Condition] = []
    for i in indexes:
        field = (form.get(f"{name}-{i}-field") or "").strip()
        operator = (form.get(f"{name}-{i}-operator") or "").strip()
        value = (form.get(f"{name}-{i}-value") or "").strip()
        if not (field or operator or value):
            continue
        if field not in fields or operator not in operators or not value:
            raise ValueError("a condition names something that was not declared")
        out.append(Condition(field, operator, value))
        if len(out) > MAX_CONDITIONS:
            raise ValueError("too many conditions")
    return tuple(out)


__all__ = [
    "CONDITION_WORD_IDS",
    "FILTER_ADVANCED",
    "REPEATABLE_ROWS",
    "REPEAT_WORD_IDS",
    "RANGE_WORD_IDS",
    "STEP_LIST",
    "STEP_STATES",
    "STEP_WORD_IDS",
    "Condition",
    "check_condition_words",
    "check_range_words",
    "check_repeat_words",
    "check_step_words",
    "date_range_valid",
    "read_conditions",
    "step_state",
]

REGISTRATION: Final[str] = """\
DONE (U2 owner): contracts moved into components.py (COMPONENTS, __all__), exported by __init__.py,
                form_parts_css joined in build.py, scripts listed in the manifest.
                Left for the host: load form-parts.js and unsaved-guard.js on the pages that draw them.
"""
