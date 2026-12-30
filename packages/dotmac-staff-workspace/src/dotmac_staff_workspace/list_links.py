"""The one place that builds addresses for a list's shared operations.

The list page itself lives at its module's own ``ListSpec.route``; every other
shared operation lives under one prefix, ``/lists/{code}/...`` on the staff
surface (the facet prefix is added by the surface, never typed here). A page, a
template or a script takes an address from here and never builds its own, so an
address cannot drift from the route it names.

``path(name, **params)`` is the surface's own address builder (``surface_path``
for a request). The names below are the route names the shared router registers.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Final
from urllib.parse import urlencode

from dotmac_ui.lists import ListQuery

__all__ = [
    "LIST_PREFIX",
    "BACK_PARAM",
    "VERSION_PARAM",
    "ROUTE_NAMES",
    "ListLinks",
    "list_route_name",
    "safe_code",
]

LIST_PREFIX: Final[str] = "/lists"
#: The query parameter that carries the version a person saw.
VERSION_PARAM: Final[str] = "version"
BACK_PARAM: Final[str] = "back"

#: Route names registered by the shared router, by operation.
FILE_KINDS: Final[tuple[str, ...]] = ("csv", "xlsx")

ROUTE_NAMES: Final[dict[str, str]] = {
    "export": "list_export",
    "export_chosen": "list_export_chosen",
    "bulk_preview": "list_bulk_preview",
    "bulk_run": "list_bulk_run",
    "confirm": "list_confirm",
    "form": "list_form",
    "form_record": "list_form_record",
    "columns": "list_columns",
    "views": "list_views",
    "choices": "list_choices",
    "say": "list_says",
    "secret": "list_secret",
    "secret_show": "list_secret_show",
    "figures": "home_figures",
}

_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")


def safe_code(code: str) -> str:
    """A list or action code that is safe to put in an address."""
    if not _CODE.fullmatch(code):
        raise ValueError("not a list or action code")
    return code


def list_route_name(operation: str) -> str:
    return ROUTE_NAMES[operation]


class ListLinks:
    """Addresses for one list. ``path`` builds a named route's local path."""

    __slots__ = ("_path", "code", "list_path")

    def __init__(self, path: Callable[..., str], code: str, list_path: str) -> None:
        self._path = path
        self.code = safe_code(code)
        self.list_path = list_path

    def list(self, query: ListQuery, **changes: Any) -> str:
        """The list page for ``query``; ``changes`` are ``ListQuery.url``'s own
        (page, sort, filters, extras). The state is written by ``ListQuery`` only."""
        return query.url(self.list_path, **changes)

    def export(self, query: ListQuery) -> str:
        """The export of what the screen shows: the same query. Paging is ignored
        by the export route, so a link from page 3 exports everything matching."""
        return query.url(self._path(ROUTE_NAMES["export"], code=self.code))

    def export_files(self, query: ListQuery) -> tuple[tuple[str, str], ...]:
        """The same export as CSV and as Excel."""
        address = self.export(query)
        joined = "&" if "?" in address else "?"
        return tuple((kind, f"{address}{joined}format={kind}") for kind in FILE_KINDS)

    def export_chosen(self) -> str:
        return self._path(ROUTE_NAMES["export_chosen"], code=self.code)

    def bulk_preview(self) -> str:
        return self._path(ROUTE_NAMES["bulk_preview"], code=self.code)

    def bulk_run(self) -> str:
        return self._path(ROUTE_NAMES["bulk_run"], code=self.code)

    def confirm(
        self, action: str, record_id: str, version: object = None, back: str = ""
    ) -> str:
        """The confirmation page of one action on one record (also the address
        a form posts to). ``version`` is the record's version as the person saw
        it; the command refuses if the record has moved on since."""
        address = self._path(
            ROUTE_NAMES["confirm"],
            code=self.code,
            action=safe_code(action),
            record_id=record_id,
        )
        pairs = {}
        if version is not None:
            pairs[VERSION_PARAM] = str(version)
        if back:
            pairs[BACK_PARAM] = back  # the list as it stood: where to come back to
        return f"{address}?{urlencode(pairs)}" if pairs else address

    def form(
        self,
        action: str,
        record_id: str | None = None,
        version: object = None,
        **prefill: str,
    ) -> str:
        """The form page of one action: a list action (``record_id`` omitted) or
        one record's. ``version`` is the record's version as the person saw it;
        ``prefill`` fills fields (the post checks them again)."""
        if record_id is None:
            address = self._path(
                ROUTE_NAMES["form"], code=self.code, action=safe_code(action)
            )
        else:
            address = self._path(
                ROUTE_NAMES["form_record"],
                code=self.code,
                action=safe_code(action),
                record_id=record_id,
            )
        pairs = {k: v for k, v in prefill.items() if v}
        if version is not None:
            pairs[VERSION_PARAM] = str(version)
        return f"{address}?{urlencode(pairs)}" if pairs else address

    def choices(self, key: str) -> str:
        """Where words find the choices of a filter that draws only some."""
        return self._path(ROUTE_NAMES["choices"], code=self.code, key=key)

    def say(self, key: str) -> str:
        """What the record chosen in one box of a form says."""
        return self._path(ROUTE_NAMES["say"], code=self.code, key=key)

    def secret(self, operation: str, record_id: str, name: str, back: str = "") -> str:
        """The page of one hidden field (``secret``), or its Show (``secret_show``)."""
        address = self._path(
            ROUTE_NAMES[operation], code=self.code, record_id=record_id, name=name
        )
        return f"{address}?{urlencode({'next': back})}" if back else address

    def views(self) -> str:
        return self._path(ROUTE_NAMES["views"], code=self.code)

    def columns(self) -> str:
        return self._path(ROUTE_NAMES["columns"], code=self.code)
