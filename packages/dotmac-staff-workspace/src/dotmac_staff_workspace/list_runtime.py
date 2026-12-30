"""What every shared list operation needs, decided once.

No request object and no template: the context a reader is given, the key a bulk
token is signed with, the query a list address becomes, and the audit entry of an
export. Routes call these and draw the result.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import STAFF, ListContext, ListSpec
from dotmac_kernel.viewer_rights import page_codes
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, ListQuery

__all__ = [
    "EXTRA_KEYS",
    "PEEK",
    "SELECT",
    "VIEW",
    "VIEWS",
    "filters_for_audit",
    "bulk_key",
    "list_definition",
    "make_context",
    "own_ids_for",
    "parse_query",
    "permission_codes",
]

_SEARCH: Final[str] = "search"
#: Page state that is not a filter: the open preview and "select all matching".
PEEK: Final[str] = "peek"
SELECT: Final[str] = "select"
#: How the rows are drawn: ``table``, ``cards``, or unset (the screen size decides).
VIEW: Final[str] = "view"
VIEWS: Final[tuple[str, ...]] = ("table", "cards")
#: ``view=board``: a list with a status, as columns (`board`).
BOARD: Final[str] = "board"
#: ``tab=all``: a list that opens on a tab shows what the address says, no more.
TAB: Final[str] = "tab"
ALL: Final[str] = "all"
EXTRA_KEYS: Final[tuple[str, ...]] = (PEEK, SELECT, VIEW, TAB)


def permission_codes(
    spec: ListSpec, catalogue: ColumnCatalogueSpec | None = None
) -> frozenset[str]:
    """Every permission a person's context should answer for this list: the read,
    export and action permissions and each column's own permission. The kernel
    says which, so its start check judges by the same list."""
    return page_codes(spec, catalogue)


def make_context(
    db: Any,
    tenant_id: UUID,
    actor: Any,
    holds: Callable[[str], bool],
    codes: Iterable[str],
    *,
    now: datetime | None = None,
) -> ListContext:
    """The reader's context: the request's session, the person, and the codes
    among ``codes`` the person holds (each decided once by ``holds``)."""
    return ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=actor,
        actor_id=str(actor.id),
        now=now or datetime.now(UTC),
        permissions=frozenset(c for c in codes if holds(c)),
        audience=STAFF,  # this workspace signs in staff only
    )


def bulk_key(secret: str) -> bytes:
    """The key a bulk token is signed with: derived, never the session secret
    itself, and different from any other use of that secret."""
    return hmac.new(secret.encode(), b"dotmac.list.bulk.v1", hashlib.sha256).digest()


def list_definition(
    spec: ListSpec,
    catalogue: ColumnCatalogueSpec,
    label: Callable[[LocalizedText], str],
    *,
    search_label: str = "",
    can_see: Callable[[str], bool] | None = None,
    page_size: int | None = None,
) -> ListDefinition:
    """The query capabilities of a list, read from its declaration: search, the
    declared filters, the catalogue's sortable columns, its default sort and its
    page sizes. Nothing else can appear in an address."""
    labels: dict[str, str] = {}
    filterable = {
        f.key
        for f in spec.filters
        if f.permission is None or can_see is None or can_see(f.permission)
    }
    # A column the viewer may not see cannot be sorted by either: the order would
    # reveal what the column holds.
    sortable_keys = {
        c.key
        for c in catalogue.columns
        if c.sortable
        and c.key != _SEARCH
        and (c.permission is None or can_see is None or can_see(c.permission))
    }
    for f in spec.filters:
        if f.key in filterable:
            labels[f.key] = label(f.label)
    for c in catalogue.columns:
        if c.key in sortable_keys:
            labels.setdefault(c.key, label(c.label))
    # One field per key: a key may be both a filter and a sort (status, priority).
    fields = [ListFieldDefinition(_SEARCH, search_label or _SEARCH, searchable=True)]
    fields += [
        ListFieldDefinition(
            key,
            text,
            filterable=key in filterable,
            sortable=key in sortable_keys,
        )
        for key, text in labels.items()
    ]
    sortable = [f.key for f in fields if f.sortable]
    if not sortable:
        raise ValueError(f"list {spec.code!r} has no sortable column")
    default = catalogue.default_sort
    return ListDefinition(
        key=spec.code.replace(".", "_"),
        fields=tuple(fields),
        default_sort=default if default in sortable else sortable[0],
        default_sort_dir=catalogue.default_direction,
        default_per_page=(
            page_size if page_size in catalogue.page_sizes else catalogue.page_size
        ),
        extra_keys=EXTRA_KEYS,
        per_page_options=tuple(catalogue.page_sizes),
    )


def parse_query(
    definition: ListDefinition, params: Iterable[tuple[str, str]]
) -> ListQuery:
    """The query a web request asks for, read by the list's own tolerant reader:
    a name the list does not declare is ignored and a value that cannot be read
    falls back to its default, keeping the rest of the state."""
    grouped: dict[str, list[str]] = {}
    for key, value in params:
        grouped.setdefault(key, []).append(value)
    return definition.query_from_request(grouped)


def own_ids_for(actor: Any) -> frozenset[str]:
    """Acting on your own account stays refused: the actor's own id."""
    ident = getattr(actor, "id", None)
    return frozenset({str(ident)}) if ident is not None else frozenset()


def filters_for_audit(query: ListQuery) -> dict[str, str]:
    """The active filters, without the search text."""
    return dict(query.filters)
