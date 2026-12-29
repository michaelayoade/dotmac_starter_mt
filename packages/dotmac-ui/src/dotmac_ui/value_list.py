# ruff: noqa: E501
"""Value list: the rules for a tenant's choice among a module's values, and the contract.

A module declares a list (statuses, priorities, segments): each value has a stable
code, a default word, a tone from the five, and marks: its ``meaning`` (shown
read-only), ``optional`` (may be switched off) and, for the list, a default for
new records and whether the tenant may add values (``tenant_may_add``). The tenant
may rename, re-tone, reorder and switch off. This module checks a submitted edit
against the declaration and answers with accepted rows or error CODES; the host
turns codes into its own sentences, so no word is typed here. Declarations are
read by shape (B1 supplies the types).

Rules: meaning and code cannot be changed; two values may not share a word (any
case, on or off); a value that is not optional, and the default for new records,
cannot be switched off; at least one value stays on; a tone is one of five.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from dotmac_ui.components import VALUE_LIST

__all__ = [
    "E_ADD_CODE",
    "E_DEFAULT_OFF",
    "E_MEANING",
    "E_NONE_ON",
    "E_ORDER",
    "E_REQUIRED_OFF",
    "E_TONE",
    "E_UNKNOWN",
    "E_WORD_EMPTY",
    "E_WORD_LONG",
    "E_WORD_SHARED",
    "MAX_ORDER",
    "MAX_WORD_LENGTH",
    "REGISTRATION",
    "TONES",
    "VALUE_LIST",
    "VALUE_LIST_WORD_IDS",
    "ValueListResult",
    "ValueRow",
    "check_value_list",
    "check_words",
    "offered",
    "read_declared",
]

TONES: Final[tuple[str, ...]] = ("neutral", "positive", "info", "warning", "negative")
VALUE_LIST_WORD_IDS: Final[tuple[str, ...]] = (
    "heading",
    "word",
    "tone",
    "order",
    "enabled",
    "meaning",
    "required",
    "move_up",
    "move_down",
)
MAX_WORD_LENGTH: Final[int] = 80
MAX_ORDER: Final[int] = 9999
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

#: Error codes the host words.
E_WORD_EMPTY: Final[str] = "word_empty"
E_WORD_LONG: Final[str] = "word_too_long"
E_WORD_SHARED: Final[str] = "word_shared"
E_TONE: Final[str] = "tone_unknown"
E_ORDER: Final[str] = "order_invalid"
E_REQUIRED_OFF: Final[str] = "required_off"
E_DEFAULT_OFF: Final[str] = "default_off"
E_NONE_ON: Final[str] = "none_on"
E_MEANING: Final[str] = "meaning_fixed"
E_UNKNOWN: Final[str] = "value_unknown"
E_ADD_CODE: Final[str] = "add_code_invalid"


def _get(raw: Any, name: str, default: Any = None) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


@dataclass(frozen=True, slots=True)
class ValueRow:
    code: str
    word: str
    tone: str
    order: int
    enabled: bool
    meaning: str | None
    optional: bool
    default_for_new: bool


@dataclass(frozen=True, slots=True)
class ValueListResult:
    rows: tuple[ValueRow, ...]
    errors: Mapping[
        str, tuple[str, ...]
    ]  # code -> error codes; "" holds list-wide ones

    @property
    def ok(self) -> bool:
        return not self.errors


def read_declared(
    raw_values: Iterable[Any], *, default_for_new: str | None = None
) -> tuple[ValueRow, ...]:
    """Read a module's declared values by shape: code, word (or label), tone, meaning, optional."""
    out = []
    for index, raw in enumerate(raw_values):
        code = _get(raw, "code")
        if not isinstance(code, str) or not _CODE.match(code):
            raise ValueError("a value needs a code of lowercase letters, digits and _")
        tone = _get(raw, "tone", "neutral")
        if tone not in TONES:
            raise ValueError(f"value {code!r} has an unknown tone")
        word = _get(raw, "word") or _get(raw, "label")
        out.append(
            ValueRow(
                code=code,
                word=str(word or ""),
                tone=tone,
                order=int(_get(raw, "order", index * 10)),
                enabled=True,
                meaning=_get(raw, "meaning"),
                optional=_get(raw, "optional", True) is not False,
                default_for_new=code == default_for_new,
            )
        )
    if len({r.code for r in out}) != len(out):
        raise ValueError("a value code is declared twice")
    return tuple(out)


def check_value_list(
    declared: Iterable[ValueRow],
    submitted: Mapping[str, Mapping[str, Any]],
    *,
    tenant_may_add: bool = False,
) -> ValueListResult:
    """Apply a tenant's edits to the declared list; refuse what the rules refuse.

    ``submitted`` maps a value code to ``{word, tone, order, enabled, meaning?}``.
    A code that is declared but not submitted keeps its declared state. Rows come
    back sorted by order (ties by declaration order) and renumbered 0, 10, 20 ....
    """
    base = {row.code: row for row in declared}
    errors: dict[str, list[str]] = {}

    def fail(code: str, error: str) -> None:
        errors.setdefault(code, []).append(error)

    merged: list[ValueRow] = []
    for code, row in base.items():
        edit = submitted.get(code)
        if edit is None:
            merged.append(row)
            continue
        if "meaning" in edit and edit["meaning"] != row.meaning:
            fail(code, E_MEANING)
        word = str(edit.get("word", row.word)).strip()
        tone = edit.get("tone", row.tone)
        enabled = edit.get("enabled", row.enabled)
        enabled = (
            enabled if isinstance(enabled, bool) else str(enabled).lower() == "true"
        )
        try:
            order = int(edit.get("order", row.order))
        except (TypeError, ValueError):
            order = -1
        if not word:
            fail(code, E_WORD_EMPTY)
        elif len(word) > MAX_WORD_LENGTH:
            fail(code, E_WORD_LONG)
        if tone not in TONES:
            fail(code, E_TONE)
            tone = row.tone
        if not 0 <= order <= MAX_ORDER:
            fail(code, E_ORDER)
            order = row.order
        if not enabled and not row.optional:
            fail(code, E_REQUIRED_OFF)
        if not enabled and row.default_for_new:
            fail(code, E_DEFAULT_OFF)
        merged.append(
            ValueRow(
                code,
                word,
                tone,
                order,
                bool(enabled),
                row.meaning,
                row.optional,
                row.default_for_new,
            )
        )
    for code, edit in submitted.items():
        if code in base:
            continue
        if not tenant_may_add:
            fail(code, E_UNKNOWN)
            continue
        if not _CODE.match(code):
            fail(code, E_ADD_CODE)
            continue
        word = str(edit.get("word", "")).strip()
        if not word:
            fail(code, E_WORD_EMPTY)
        tone = edit.get("tone", "neutral")
        if tone not in TONES:
            fail(code, E_TONE)
            tone = "neutral"
        merged.append(
            ValueRow(
                code,
                word,
                tone,
                int(edit.get("order", MAX_ORDER)),
                edit.get("enabled", True) is not False,
                None,
                True,
                False,
            )
        )

    seen: dict[str, str] = {}
    for row in merged:  # two values may not share a word, on or off
        key = row.word.casefold()
        if not key:
            continue
        if key in seen:
            fail(row.code, E_WORD_SHARED)
            fail(seen[key], E_WORD_SHARED)
        else:
            seen[key] = row.code
    if merged and not any(r.enabled for r in merged):
        fail("", E_NONE_ON)

    ordered = sorted(enumerate(merged), key=lambda pair: (pair[1].order, pair[0]))
    renumbered = tuple(
        ValueRow(
            r.code,
            r.word,
            r.tone,
            position * 10,
            r.enabled,
            r.meaning,
            r.optional,
            r.default_for_new,
        )
        for position, (_, r) in enumerate(ordered)
    )
    return ValueListResult(
        renumbered, {k: tuple(dict.fromkeys(v)) for k, v in errors.items()}
    )


def offered(rows: Iterable[ValueRow]) -> tuple[ValueRow, ...]:
    """What people are offered: switched-off values are left out. Records that
    already hold one keep showing it; that is the reader's job, not this list's."""
    return tuple(r for r in rows if r.enabled)


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    missing = [w for w in VALUE_LIST_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared value list words: " + ", ".join(missing))
    return words


REGISTRATION: Final[str] = """\
DONE (U2 owner): VALUE_LIST moved into components.py (COMPONENTS, __all__), exported by __init__.py,
                value_list_css joined in build.py, value-list.js listed in the manifest.
                Left for the host: load value-list.js on pages that draw the list.
"""
