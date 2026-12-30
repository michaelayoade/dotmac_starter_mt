"""Picking a linked record on a step-by-step page: the same choices, under the
same rights, as any form's record box."""

from __future__ import annotations

from dotmac_kernel.contributions import refuse_undeclared_data
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.list_of import _is_off, _RecordChoices
from dotmac_kernel.lists import ListContext


def record_choices(
    ctx: ListContext, code: str, words: str = ""
) -> tuple[tuple[str, str], ...]:
    """``(id, title)`` of records of the data ``code`` that may be newly chosen
    by this person: the first of them, or those whose title holds ``words``."""
    return _RecordChoices(code, "")._ask(ctx, titled=words, offered=True)[0]


def record_title(ctx: ListContext, code: str, value: str) -> str | None:
    """The title of a record this person may choose; ``None`` for any other id,
    a hidden record and a missing one alike."""
    try:
        found = _RecordChoices(code, "")._ask(ctx, ids=(value,), offered=True)[0]
    except QueryRefused:  # not an id at all
        return None
    return dict(found).get(value)


def seen_records(
    ctx: ListContext, code: str, words: str = "", ids: tuple[str, ...] = ()
) -> tuple[tuple[tuple[str, str], ...], bool] | None:
    """``((id, title), ...), more`` of records of the data ``code`` this person
    may see, also those no longer newly chosen; ``None``: the data isn't
    composed here."""
    refuse_undeclared_data(code)
    if _is_off(code):
        return None
    try:
        return _RecordChoices(code, "")._ask(ctx, titled=words, ids=ids)
    except QueryRefused:  # not an id at all
        return (), False


__all__ = ["record_choices", "record_title", "seen_records"]
