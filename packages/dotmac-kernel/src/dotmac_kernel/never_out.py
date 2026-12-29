"""Records that never go outward (``kind(..., never_out="why")``).

Who sees such a record is the record's own rule. The mark closes the roads that
carry it elsewhere, each in the kernel: files and the API (``screen_only``),
automations, outgoing messages and AI (``never_outward``), history, removal
previews and refusals. This module is the start's guard for what a declaration
could still give out. Hand-written code that reads a table itself is not seen.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from dotmac_kernel.datasets import Dataset
from dotmac_kernel.doctype import KindError, field_of, kinds_by_table
from dotmac_kernel.measures import Measure
from dotmac_kernel.report_declarations import ReportDefinition


def check_never_out(modules: Sequence[Any]) -> None:
    """Name every marked record a declared road still gives out."""
    from dotmac_kernel.doctype_resource import all_resources

    # a hand-made list stands in its module's ``datasets``, not among what the
    # module contributes
    if faults := roads_out(
        kinds_by_table(),
        (
            *(item.data for item in all_resources()),
            *(d for module in modules for d in getattr(module, "datasets", ())),
        ),
        tuple(
            c.entry for module in modules for c in getattr(module, "contributions", ())
        ),
    ):
        raise KindError("records that never go outward: " + "; ".join(faults))


def roads_out(
    kinds: Any, datasets: Sequence[Dataset], declared: Sequence[object]
) -> list[str]:
    """``kinds``: by table name, ``(kind, model)``; ``declared``: what modules
    contribute."""
    every = tuple((kind, model.__table__) for kind, model in kinds.values())
    marked = {kind.code for kind, _ in every if kind.never_out}
    faults: list[str] = []
    for kind, table in every:
        if kind.code not in marked:
            faults += [
                f"{said.link}: listed and chosen from {kind.code}"
                for column in table.columns
                if (said := field_of(column)) is not None and said.link in marked
            ]
        elif any(
            name in table.c
            and (said := field_of(table.c[name])) is not None
            and said.link
            and said.link not in marked
            for name in kind.parents
        ):
            faults.append(f"{kind.code}: a part of another record's page and history")
    everything = (*datasets, *(d for d in declared if isinstance(d, Dataset)))
    data = {d.code for d in everything if d.never_out}
    tables = {
        name
        for kind, table in every
        if kind.code in marked
        for name in (table.fullname, table.name)
    }
    for each in everything:
        if each.never_out:
            continue
        named = (
            *(link.dataset for link in each.related),
            *(column.record for column in each.columns if column.record),
            *(item.record for item in each.filters if item.record),
        )
        faults += [f"{n}: read by the list {each.code}" for n in named if n in data]
        faults += [
            f"{t}: its table is read by the list {each.code}"
            for t in (each.table, *each.reaches)
            if t in tables
        ]
    for item in declared:
        if isinstance(item, Measure) and item.dataset in data:
            faults.append(f"{item.dataset}: counted by a measure")
        elif isinstance(item, ReportDefinition) and item.shape.dataset in data:
            faults.append(f"{item.shape.dataset}: the source of report {item.code}")
        elif hasattr(item, "visible") and item.visible is None:
            # issued papers are listed by the right alone without ``visible``
            code = str(getattr(item, "code", ""))
            if code in data | marked | tables:
                faults.append(f"{code}: its papers are listed by the right alone")
        elif hasattr(item, "hides_recipient") and not item.hides_recipient:
            code = str(getattr(item, "code", ""))
            about = str(getattr(item, "about", ""))
            faults += [
                f"{name}: the message list names who {code} told"
                for name in data
                if about == name or code.startswith(name)
            ]
    return sorted(set(faults))


__all__ = ["check_never_out", "roads_out"]
