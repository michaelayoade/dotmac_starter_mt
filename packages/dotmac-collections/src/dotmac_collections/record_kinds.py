"""The definitions of collections' records that only its own commands write:
what each is, how it ends and what refuses removal. Nothing is made, changed,
taken out or listed from these; no change history, which would show a record to
readers without the right to it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_collections.models import (
    CollectionCase,
    CollectionHold,
    CollectionPolicy,
)

#: Rights these definitions need that the module had not declared. Nobody holds
#: a change right: the records change by the module's actions only.
_WHAT = (("hold", "collection hold"),)
RIGHTS = tuple(
    PermissionSpec(f"collections.{name}.read", f"See {what} records.", ("admin",))
    for name, what in _WHAT
) + tuple(
    PermissionSpec(
        f"collections.{name}.change", f"Change {what} records.", held_by_nobody=True
    )
    for name, what in _WHAT
)


def _record(
    name: str,
    label: str,
    title: str,
    lifecycle: object,
    ends: str,
    made_by: tuple[str, ...] = (),
) -> object:
    return kind(
        f"collection_{name}",
        label,
        read=f"collections.{name}.read",
        change=f"collections.{name}.change",
        lifecycle=lifecycle,
        sees=EVERYONE_WITH_THE_RIGHT,
        title=title,
        screen_only="Its own commands write it.",
        ends=kept(ends),
        made_by=made_by,
    )


# History off: not switched on until it asks the record's own right (D-493).
audited(record=False)(CollectionPolicy)
audited(record=False)(CollectionCase)
audited(record=False)(CollectionHold)
existing(
    CollectionHold,
    _record(
        "hold",
        "Collection hold",
        "external_ref",
        none("live until a lift is recorded beside it"),
        "A hold is never removed: its lift is recorded beside it.",
        made_by=(
            "collections.chasing_case.arrange",
            "money_flows.arrangement_road",
        ),
    ),
    external_ref=text("Reference", 255),
)
