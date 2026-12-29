"""An action's question answered from what its module suggests for the record.

    ask={"matches": suggested("Matches", of=matches_for, many=True)}

``of(ctx, record_id)`` answers the choices for that record, now. It reads only,
and offers nothing the person of ``ctx`` may not see. The form shows its answer
with the reason beside each; the answer given is checked against a fresh one,
with the record locked, so an old or made-up choice is refused.

Where the choices are records the person ticks, several of their own:

    ask={"invoices": some_of("Invoices", "billing_invoice", where=open_of,
                             shows=("document_number", "due_date", open_left))}

``where(ctx, record_id)`` gives the ids that may be ticked for this record,
never a search. They are read through that kind's own list, so nobody is
offered what they may not see; outsiders are asked such a question too.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Suggestion:
    value: str
    label: str
    #: Why it is suggested.
    why: str = ""

    @property
    def words(self) -> str:
        return f"{self.label} ({self.why})" if self.why else self.label


@dataclass(frozen=True, slots=True)
class Suggested:
    label: str
    of: Callable[[Any, UUID], Sequence[Suggestion]]
    #: One or several may be chosen; the command gets a list.
    many: bool = False
    #: Of several: as many as must, and may, be chosen. ``most`` may be a setting.
    least: int = 0
    most: Any = None
    #: The choices are read as the asker sees them, so an outsider may be asked.
    seen_only: bool = False


def suggested(
    label: str,
    *,
    of: Callable[[Any, UUID], Sequence[Suggestion]],
    many: bool = False,
) -> Suggested:
    return Suggested(label, of, many)


#: One page of a list; the ids are read a page at a time.
_PAGE = 100


def some_of(
    label: str,
    kind: str,
    *,
    where: Callable[[Any, UUID], Sequence[Any]],
    shows: Sequence[str | Callable[[Any, UUID], object]],
    least: int = 1,
    most: Any = 50,
) -> Suggested:
    """Several records of ``kind`` to tick, in the order ``where`` gives them.
    ``shows`` names columns of the kind, or works a figure out for one row."""
    if not shows:
        raise ValueError(f"{kind}: say what each row shows")

    def of(ctx: Any, record_id: UUID) -> Sequence[Suggestion]:
        ids = list(dict.fromkeys(str(found) for found in where(ctx, record_id)))
        rows = _seen(ctx, kind, ids, [s for s in shows if isinstance(s, str)])
        out = []
        for key in ids:
            row = rows.get(key)
            if row is None:
                continue
            said = [
                str(row.get(one) if isinstance(one, str) else one(ctx, UUID(key)))
                for one in shows
            ]
            out.append(Suggestion(key, said[0], ", ".join(said[1:])))
        return out

    return Suggested(label, of, True, least, most, True)


def _seen(
    ctx: Any, kind: str, ids: Sequence[str], columns: Sequence[str]
) -> dict[str, Any]:
    """The rows of ``ids`` this person sees on the kind's list; no others."""
    # imported here: the resources are built on the questions
    from dotmac_kernel.audit_record import signed_in_person
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.dataset_query import QueryRefused
    from dotmac_kernel.datasets import DatasetQuery, Viewer
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.web_surfaces import STAFF

    item = next((r for r in all_resources() if r.model.__kind__.code == kind), None)
    person: Any = signed_in_person(ctx.db)
    if item is None or person is None:
        return {}
    if ctx.audience == STAFF and not ctx.can(item.model.__kind__.read):
        return {}
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    found: dict[str, Any] = {}
    for start in range(0, len(ids), _PAGE):
        some = tuple(ids[start : start + _PAGE])
        query = DatasetQuery(viewer, ("id", *columns), {}, None, len(some), ids=some)
        try:
            page = item.data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query)
        except QueryRefused:
            return {}
        found.update((str(row["id"]), row) for row in page.rows)
    return found


class SuggestedOptions:
    """The choices of one question's box (``lists.RecordOptions``)."""

    def __init__(self, asked: Suggested, record_id: str = "") -> None:
        self.asked = asked
        self.record_id = record_id

    def _now(self, ctx: Any) -> tuple[tuple[str, str], ...]:
        if not self.record_id:
            return ()
        return tuple(
            (s.value, s.words) for s in self.asked.of(ctx, UUID(self.record_id))
        )

    def __call__(self, ctx: Any) -> tuple[tuple[str, str], ...]:
        return self._now(ctx)

    def named(self, ctx: Any, values: Sequence[str]) -> tuple[tuple[str, str], ...]:
        return tuple(pair for pair in self._now(ctx) if pair[0] in values)

    def find(self, ctx: Any, words: str) -> tuple[tuple[str, str], ...]:
        return tuple(p for p in self._now(ctx) if words.lower() in p[1].lower())

    def more(self, ctx: Any) -> bool:
        return False

    def for_record(self, ctx: Any, record_id: str) -> SuggestedOptions:
        return SuggestedOptions(self.asked, record_id)


__all__ = ["Suggested", "SuggestedOptions", "Suggestion", "some_of", "suggested"]
