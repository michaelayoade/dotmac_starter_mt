"""What choosing a record in a form says about it (D-685).

A module declares on its manifest, for a kind of record, one sentence the form
shows under the box once somebody picks it: "this customer's account is stopped
for money". Any module may add one, not only the record's owner. The server
words it. Nothing is refused by it: a person without ``right`` is told nothing,
and a sentence that can't be worked out is left out.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import UUID

from dotmac_kernel.contributions import choice_says
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import LocalizedText

__all__ = ["ChoiceSays", "declared_for", "sentences"]

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ChoiceSays:
    #: ``module.name``, once in an application.
    code: str
    #: What is chosen: the data code of a link (``customers.customer``) or the
    #: record kind of a lookup.
    kind: str
    #: The right to see the fact; without it nothing is said.
    right: str
    #: ``say(ctx, record_id)``: the sentence, or None. It only reads.
    say: Callable[[ListContext, UUID], LocalizedText | None]
    #: The forms it is said on (list codes); empty: every form that picks it.
    on: tuple[str, ...] = ()


def declared_for(form: str, kinds: frozenset[str]) -> tuple[ChoiceSays, ...]:
    """What the running modules say of a box of ``form`` that picks ``kinds``."""
    return tuple(
        one
        for one in choice_says()
        if one.kind in kinds and (not one.on or form in one.on)
    )


def sentences(
    ctx: ListContext,
    holds: Callable[[str], bool],
    entries: tuple[ChoiceSays, ...],
    chosen: str,
) -> list[LocalizedText]:
    """The sentences about ``chosen``. The caller has found that the person may
    pick that record; ``holds`` answers for them now."""
    try:
        record_id = UUID(chosen)
    except ValueError:
        return []
    found = []
    for one in entries:
        try:
            if not holds(one.right):
                continue
            # read only, and a failed statement does not spoil the form's save
            savepoint = ctx.db.begin_nested()
            try:
                words = one.say(
                    replace(ctx, permissions=ctx.permissions | {one.right}), record_id
                )
            finally:
                savepoint.rollback()
        except Exception:  # a module that doesn't answer stops nothing
            _log.warning("what %s says was left out", one.code, exc_info=True)
            continue
        if words is not None:
            found.append(words)
    return found
