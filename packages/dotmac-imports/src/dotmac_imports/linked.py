"""A linked record written by name in a file, found through ``record=``.

The record's data object is asked with the person's own rights and audience,
for the records that may be newly chosen, so a file can only name what its
sender could pick on a form. The words are a record's title fields together, or
its `code` or `number`. They must name exactly one record; a name that is unknown, not
theirs or shared by two records refuses the row, and so does data too large to
read whole. Nothing is guessed. The audience is the one stored on the run.
"""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import Dataset, DatasetQuery, Use, Viewer
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

from dotmac_imports.access import ImportCaller, held_rights
from dotmac_imports.values import ValueRefused

_PAGE: Final = 500
#: A record's own code or number, which names it by itself.
_OWN: Final = ("code", "number")
#: Records of one data object read to match names.
MOST_RECORDS: Final = 10_000


class Records:
    """The names of linked records for one group of rows."""

    def __init__(
        self, db: Session, caller: ImportCaller, audience: str, home: str = ""
    ) -> None:
        #: The module of the records the file makes.
        self.home = home
        self.db = db
        self.caller = caller
        self.audience = audience
        self._known: dict[str, dict[str, set[str]] | None] = {}

    def key(self, code: str, text: str) -> str:
        """The key of the record of `code` that `text` names."""
        if code not in self._known:
            self._known[code] = self._names(code)
        names = self._known[code]
        if names is None:
            raise ValueRefused(
                "too_many_records", "too many records to look up by name"
            )
        found = names.get(text.strip().casefold(), set())
        if len(found) > 1:
            raise ValueRefused("record_not_clear", "several records have this name")
        if not found:
            raise ValueRefused("record_not_found", "no such record")
        return next(iter(found))

    def _names(self, code: str) -> dict[str, set[str]] | None:
        data = next((d for d in installed_datasets() if d.code == code), None)
        if data is None or data.key is None:
            return {}
        named = data.named_by
        rights = _rights(data, named)
        asked = [*rights, data.sees_all, *(c.permission for c in data.columns)]
        held = held_rights(self.db, self.caller, [a for a in asked if a])
        if not set(rights) <= held:
            return {}
        viewer = Viewer(self.caller.person_id, held.__contains__, self.audience)
        # Its code or number names a record on its own, where the person may
        # read it.
        code_field = tuple(
            c.name
            for c in data.columns
            if c.name in _OWN and (not c.permission or c.permission in held)
        )
        # where a computed column speaks for the title, a staff file may still
        # quote the title; an outsider is never given it
        stored: tuple[str, ...] = ()
        if data.shown_as and self.audience == STAFF:
            title = data.title
            stored = (title,) if isinstance(title, str) else tuple(title)
        columns = tuple(dict.fromkeys((data.key, *named, *stored, *code_field)))
        reader: Any = data.reader
        names: dict[str, set[str]] = {}
        after: str | None = None
        read = 0
        while True:
            page = reader.page(
                self.db,
                TenantScope(self.caller.tenant_id),
                DatasetQuery(
                    viewer,
                    columns,
                    {},
                    after,
                    _PAGE,
                    # the stored title is on no list, but goes into a file
                    road=Use.FILE if stored else Use.LIST,
                    offered=True,
                    chooses_for=self.home,
                ),
            )
            for row in page.rows:
                said = [
                    data.name_of(row),
                    *(row[name] for name in (*stored, *code_field)),
                ]
                for text in said:
                    if words := str(text or "").strip().casefold():
                        names.setdefault(words, set()).add(str(row[data.key]))
            read += len(page.rows)
            if read > MOST_RECORDS:
                return None
            if page.next is None:
                return names
            after = page.next


def _rights(data: Dataset, named: tuple[str, ...]) -> tuple[str, ...]:
    """The rights to name its records: the data's and its title fields'."""
    said = [c.permission for c in data.columns if c.name in named]
    return tuple(r for r in (data.permission, *said) if r)


__all__ = ["MOST_RECORDS", "Records"]
