"""Conditions, version 1: declared facts, checking on save, judging on use.

Standard library only. Written form, types, operators and the order of checks
are the condition shape of 20 December 2026 (sections 1 to 5).

A condition is ``{"field_key": ..., "operator": ..., "value": ...}``; a rule holds
a list of them and all must match; an empty list matches everything.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

# -- vocabulary ---------------------------------------------------------------

EQUALS = "equals"
NOT_EQUALS = "not_equals"
IN = "in"
NOT_IN = "not_in"
IS_EMPTY = "is_empty"
IS_NOT_EMPTY = "is_not_empty"

OPERATORS = (EQUALS, NOT_EQUALS, IN, NOT_IN, IS_EMPTY, IS_NOT_EMPTY)
MANY_OPERATORS = (IN, NOT_IN, IS_EMPTY, IS_NOT_EMPTY)
RESERVED_OPERATORS = (
    "greater_than",
    "greater_than_or_equal",
    "less_than",
    "less_than_or_equal",
    "contains",
)

STRING = "string"
ENUM = "enum"
UUID_TYPE = "uuid"
CATEGORY = "category"
PLACE = "place"
VALUE_TYPES = (STRING, ENUM, UUID_TYPE, CATEGORY, PLACE)
RESERVED_TYPES = ("integer", "decimal", "boolean", "date", "datetime")
ALWAYS_MANY = (CATEGORY, PLACE)

#: Results of judging one condition. Only MATCHED counts as a match.
MATCHED = "matched"
NOT_MATCHED = "not_matched"
MISSING = "missing"
INVALID = "invalid"
UNDECLARED = "undeclared"
RESULTS = (MATCHED, NOT_MATCHED, MISSING, INVALID, UNDECLARED)

#: Refusal codes on save.
CONDITION_INVALID = "condition_invalid"
CONDITIONS_TOO_MANY = "conditions_too_many"
CONDITION_GROUP_UNSUPPORTED = "condition_group_unsupported"
CONDITION_FIELD_UNDECLARED = "condition_field_undeclared"
CONDITION_OPERATOR_UNSUPPORTED = "condition_operator_unsupported"
CONDITION_VALUE_INVALID = "condition_value_invalid"
CONDITION_VALUE_EMPTY = "condition_value_empty"
CONDITION_VALUES_TOO_MANY = "condition_values_too_many"
CONDITION_VALUE_UNKNOWN = "condition_value_unknown"

MAX_CONDITIONS = 20
MAX_VALUES = 100
MAX_VALUE_LENGTH = 200

_KEYS = frozenset({"field_key", "operator", "value"})
_FACT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


class FactDeclarationError(ValueError):
    """A fact declaration the application must correct at start-up."""


class ConditionError(ValueError):
    """A condition refused on save: `code` and the condition's position
    (`index`, from 0; None for the whole list)."""

    def __init__(self, code: str, index: int | None, message: str = "") -> None:
        super().__init__(message or f"{code} at {index}")
        self.code = code
        self.index = index


# -- declaring facts ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Fact:
    """One fact a subject kind can be judged on. Codes and ids, never names,
    phone numbers or address text. Operators follow from the type."""

    key: str
    label: str
    value_type: str
    many: bool = False
    values: tuple[str, ...] = ()
    lookup: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not _FACT_KEY.match(self.key):
            raise FactDeclarationError(
                f"fact key {self.key!r} must match {_FACT_KEY.pattern}"
            )
        if not isinstance(self.label, str) or not 1 <= len(self.label.strip()) <= 80:
            raise FactDeclarationError(
                f"fact {self.key!r} needs a label of 1 to 80 characters"
            )
        if self.value_type in RESERVED_TYPES:
            raise FactDeclarationError(
                f"fact {self.key!r}: type {self.value_type!r} is reserved for later"
            )
        if self.value_type not in VALUE_TYPES:
            raise FactDeclarationError(
                f"fact {self.key!r}: unknown type {self.value_type!r}"
            )
        if self.value_type in ALWAYS_MANY and not self.many:
            object.__setattr__(self, "many", True)
        if self.value_type == UUID_TYPE and self.many:
            raise FactDeclarationError(
                f"fact {self.key!r}: a uuid fact holds one value"
            )
        values = tuple(self.values)
        object.__setattr__(self, "values", values)
        if self.value_type == ENUM:
            if not values:
                raise FactDeclarationError(f"enum fact {self.key!r} needs its values")
            if any(not isinstance(v, str) or not v.strip() for v in values):
                raise FactDeclarationError(f"enum fact {self.key!r} has a blank value")
            if len({normalise(v) for v in values}) != len(values):
                raise FactDeclarationError(f"enum fact {self.key!r} repeats a value")
        elif values:
            raise FactDeclarationError(
                f"fact {self.key!r}: values belong to enum facts only"
            )
        if self.lookup is not None and (
            not isinstance(self.lookup, str) or not self.lookup.strip()
        ):
            raise FactDeclarationError(
                f"fact {self.key!r}: lookup must be a name or None"
            )

    @property
    def operators(self) -> tuple[str, ...]:
        return MANY_OPERATORS if self.many else OPERATORS


def check_declarations(kinds: Mapping[str, Sequence[Fact]]) -> None:
    """Refuse at start-up: a double key inside a kind, or the same key with
    another type or `many` in a second kind. `kinds` maps kind code to facts."""
    seen: dict[str, tuple[str, bool, str]] = {}
    for code, facts in kinds.items():
        keys: set[str] = set()
        for fact in facts:
            if not isinstance(fact, Fact):
                raise FactDeclarationError(
                    f"subject kind {code!r}: facts must be Fact objects"
                )
            if fact.key in keys:
                raise FactDeclarationError(
                    f"subject kind {code!r} declares {fact.key!r} twice"
                )
            keys.add(fact.key)
            shape = (fact.value_type, fact.many)
            earlier = seen.get(fact.key)
            if earlier is not None and earlier[:2] != shape:
                raise FactDeclarationError(
                    f"fact {fact.key!r} is {shape[0]} in {code!r} "
                    f"but {earlier[0]} in {earlier[2]!r}"
                )
            seen.setdefault(fact.key, (*shape, code))


# -- comparing ---------------------------------------------------------------


def normalise(value: object) -> str:
    """The one comparison: trim and casefold. Inner spaces and accents count."""
    return str(value).strip().casefold()


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_list(value: object) -> bool:
    return isinstance(value, (list, tuple))


def _uuid_form(text: str) -> str | None:
    """The 36-character lower-case form, or None when the text is not one."""
    text = text.strip()
    if len(text) != 36:
        return None
    try:
        return str(UUID(text))
    except ValueError:
        return None


# -- saving -------------------------------------------------------------------


def clean_conditions(
    raw: object,
    facts: Sequence[Mapping[str, Fact]],
    *,
    all_kinds: bool,
    known_values: Mapping[str, Sequence[str]] | None = None,
) -> list[dict[str, object]]:
    """Check conditions for saving and return them in the stored form.

    `facts` holds one mapping per subject kind the rule covers (every kind
    declared when it names none). With `all_kinds` the rule names kinds and
    each fact must be declared by all of them; otherwise by at least one.
    Raises `ConditionError` at the first fault."""
    if not _is_list(raw):
        raise ConditionError(CONDITION_INVALID, None, "conditions must be a list")
    if len(raw) > MAX_CONDITIONS:  # type: ignore[arg-type]
        raise ConditionError(
            CONDITIONS_TOO_MANY, None, f"at most {MAX_CONDITIONS} conditions"
        )
    known = known_values or {}
    return [
        _clean_one(item, index, facts, all_kinds, known)
        for index, item in enumerate(raw)  # type: ignore[arg-type]
    ]


def _clean_one(
    item: object,
    index: int,
    facts: Sequence[Mapping[str, Fact]],
    all_kinds: bool,
    known: Mapping[str, Sequence[str]],
) -> dict[str, object]:
    if not isinstance(item, Mapping):
        raise ConditionError(CONDITION_INVALID, index, "a condition must be an object")
    if "group" in item:
        raise ConditionError(
            CONDITION_GROUP_UNSUPPORTED, index, "groups are not supported yet"
        )
    if set(item) != _KEYS:
        raise ConditionError(
            CONDITION_INVALID,
            index,
            "a condition has exactly field_key, operator and value",
        )
    key, operator, value = item["field_key"], item["operator"], item["value"]
    declared = [f[key] for f in facts if isinstance(key, str) and key in f]
    present = len(declared) == len(facts) if all_kinds else bool(declared)
    if not isinstance(key, str) or not declared or not present:
        raise ConditionError(
            CONDITION_FIELD_UNDECLARED, index, f"fact {key!r} is not declared"
        )
    fact = declared[0]
    if not isinstance(operator, str) or operator not in fact.operators:
        raise ConditionError(
            CONDITION_OPERATOR_UNSUPPORTED,
            index,
            f"operator {operator!r} does not fit {key!r}",
        )
    if operator in (IS_EMPTY, IS_NOT_EMPTY):
        if value is not None:
            raise ConditionError(
                CONDITION_VALUE_INVALID, index, f"{operator} takes no value"
            )
        return {"field_key": key, "operator": operator, "value": None}
    enum_words = [v for f in declared if f.value_type == ENUM for v in f.values]
    allowed_known = known.get(key)
    if operator in (IN, NOT_IN):
        if not _is_list(value):
            raise ConditionError(
                CONDITION_VALUE_INVALID, index, f"{operator} needs a list"
            )
        if not value:  # type: ignore[arg-type]
            raise ConditionError(
                CONDITION_VALUE_EMPTY, index, "an empty list would mean anything"
            )
        if len(value) > MAX_VALUES:  # type: ignore[arg-type]
            raise ConditionError(
                CONDITION_VALUES_TOO_MANY, index, f"at most {MAX_VALUES} values"
            )
        items: list[object] = list(value)  # type: ignore[arg-type]
    else:
        if _is_list(value) or not _is_text(value):
            raise ConditionError(
                CONDITION_VALUE_INVALID, index, f"{operator} needs one text"
            )
        items = [value]
    stored: list[str] = []
    seen: set[str] = set()
    for one in items:
        text = _clean_value(one, index, fact, enum_words, allowed_known)
        if normalise(text) not in seen:
            seen.add(normalise(text))
            stored.append(text)
    return {
        "field_key": key,
        "operator": operator,
        "value": stored if operator in (IN, NOT_IN) else stored[0],
    }


def _clean_value(
    one: object,
    index: int,
    fact: Fact,
    enum_words: Sequence[str],
    known: Sequence[str] | None,
) -> str:
    if not _is_text(one):
        raise ConditionError(CONDITION_VALUE_INVALID, index, "values must be text")
    text = one.strip()  # type: ignore[attr-defined]
    if len(text) > MAX_VALUE_LENGTH:
        raise ConditionError(
            CONDITION_VALUE_INVALID, index, f"over {MAX_VALUE_LENGTH} characters"
        )
    if not text:
        raise ConditionError(CONDITION_VALUE_EMPTY, index, "a blank value")
    if fact.value_type == UUID_TYPE:
        form = _uuid_form(text)
        if form is None:
            raise ConditionError(CONDITION_VALUE_INVALID, index, "not a uuid")
        text = form
    if fact.value_type == ENUM:
        by_word = {normalise(w): w for w in enum_words}
        if normalise(text) not in by_word:
            raise ConditionError(
                CONDITION_VALUE_UNKNOWN, index, f"{text!r} is not a declared value"
            )
        text = by_word[normalise(text)]
    if known is not None:
        by_known = {normalise(w): w for w in known}
        if normalise(text) not in by_known:
            raise ConditionError(
                CONDITION_VALUE_UNKNOWN, index, f"{text!r} is not a known value"
            )
        text = by_known[normalise(text)]
    return text


# -- judging ------------------------------------------------------------------


def _fact_words(fact: Fact, raw: object) -> tuple[str, list[str]] | None:
    """(status, normalised words). status is INVALID or MISSING or MATCHED
    (meaning present). None never happens; kept simple for the caller."""
    if raw is None:
        return MISSING, []
    if fact.many:
        if _is_text(raw):
            items: list[object] = [raw]
        elif _is_list(raw):
            items = list(raw)  # type: ignore[call-overload]
        else:
            return INVALID, []
    else:
        if not _is_text(raw):
            return INVALID, []
        items = [raw]
    if any(not _is_text(i) for i in items):
        return INVALID, []
    if fact.value_type == UUID_TYPE:
        forms = [_uuid_form(i) for i in items if i.strip()]  # type: ignore[attr-defined]
        if any(f is None for f in forms):
            return INVALID, []
    words = [w for w in (normalise(i) for i in items) if w]
    return (MATCHED if words else MISSING), words


def judge(
    condition: object, declared: Mapping[str, Fact], facts: Mapping[str, object]
) -> str:
    """The result of one condition against the facts of one subject."""
    if not isinstance(condition, Mapping) or set(condition) != _KEYS:
        return INVALID
    key, operator, value = (
        condition["field_key"],
        condition["operator"],
        condition["value"],
    )
    if not isinstance(key, str) or key not in declared:
        return UNDECLARED
    fact = declared[key]
    if not isinstance(operator, str) or operator not in fact.operators:
        return INVALID
    wanted: set[str] = set()
    if operator in (EQUALS, NOT_EQUALS):
        if not _is_text(value):
            return INVALID
        wanted = {normalise(value)}
    elif operator in (IN, NOT_IN):
        if not _is_list(value) or any(not _is_text(v) for v in value):  # type: ignore[attr-defined]
            return INVALID
        wanted = {normalise(v) for v in value}  # type: ignore[attr-defined]
    elif value is not None:
        return INVALID
    status, words = _fact_words(fact, facts.get(key))
    if status == INVALID:
        return INVALID
    if operator == IS_EMPTY:
        return MATCHED if status == MISSING else NOT_MATCHED
    if status == MISSING:
        return MISSING
    if operator == IS_NOT_EMPTY:
        return MATCHED
    named = bool(wanted & set(words))
    if operator in (EQUALS, IN):
        return MATCHED if named else NOT_MATCHED
    return NOT_MATCHED if named else MATCHED


def judge_all(
    conditions: Sequence[object],
    declared: Mapping[str, Fact],
    facts: Mapping[str, object],
) -> tuple[bool, list[str]]:
    """Judge every condition (none is skipped). Matches when all matched; an
    empty list matches."""
    results = [judge(c, declared, facts) for c in conditions]
    return all(r == MATCHED for r in results), results


def trace_entries(
    conditions: Sequence[object], results: Sequence[str]
) -> list[dict[str, object]]:
    """`{"field_key", "operator", "result"}` per condition, in rule order."""
    out: list[dict[str, object]] = []
    for condition, result in zip(conditions, results, strict=True):
        key = operator = ""
        if isinstance(condition, Mapping):
            key = str(condition.get("field_key", ""))
            operator = str(condition.get("operator", ""))
        out.append({"field_key": key, "operator": operator, "result": result})
    return out


__all__ = [
    "ALWAYS_MANY",
    "CATEGORY",
    "CONDITIONS_TOO_MANY",
    "CONDITION_FIELD_UNDECLARED",
    "CONDITION_GROUP_UNSUPPORTED",
    "CONDITION_INVALID",
    "CONDITION_OPERATOR_UNSUPPORTED",
    "CONDITION_VALUES_TOO_MANY",
    "CONDITION_VALUE_EMPTY",
    "CONDITION_VALUE_INVALID",
    "CONDITION_VALUE_UNKNOWN",
    "ENUM",
    "EQUALS",
    "IN",
    "INVALID",
    "IS_EMPTY",
    "IS_NOT_EMPTY",
    "MATCHED",
    "MISSING",
    "NOT_EQUALS",
    "NOT_IN",
    "NOT_MATCHED",
    "OPERATORS",
    "PLACE",
    "RESULTS",
    "STRING",
    "UNDECLARED",
    "UUID_TYPE",
    "VALUE_TYPES",
    "ConditionError",
    "Fact",
    "FactDeclarationError",
    "check_declarations",
    "clean_conditions",
    "judge",
    "judge_all",
    "normalise",
    "trace_entries",
]
