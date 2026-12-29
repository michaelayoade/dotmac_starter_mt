"""A ready-made report a module ships, declared as data.

A module contributes one to ``reporting.reports`` and names ``reporting`` in
``works_with``; it imports nothing of the reporting module. An organisation may
change, hide or put back each: its choice is kept by reporting, never here."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: The extension point reporting owns.
REPORTS_POINT = "reporting.reports"
#: Ready examples of export layouts, as data.
LAYOUT_EXAMPLES_POINT = "reporting.layout_examples"


@dataclass(frozen=True, slots=True)
class Total:
    column: str
    operation: str = "sum"

    @property
    def name(self) -> str:
        return f"{self.operation}_{self.column}"


@dataclass(frozen=True, slots=True)
class ReportShape:
    dataset: str
    filters: Mapping[str, str] = field(default_factory=dict)
    group_by: tuple[str, ...] = ()
    totals: tuple[Total, ...] = ()
    #: Chosen columns: one line per record. Not together with a grouping.
    columns: tuple[str, ...] = ()
    #: A date field a period cuts by, for a list that has no period of its own.
    by_date: str = ""
    #: A column that keeps lines apart and is not shown: the person behind a
    #: name two people may have. Only with a grouping.
    apart: str = ""
    #: The grouping columns it stands beside: without any of them it splits
    #: nothing, so a sum never breaks into single records with no name.
    apart_beside: tuple[str, ...] = ()

    @property
    def kept_apart(self) -> str:
        """``apart``, while every column it stands beside is grouped by."""
        beside = self.apart_beside
        return self.apart if beside and set(beside) <= set(self.group_by) else ""


@dataclass(frozen=True, slots=True)
class ReportDefinition:
    #: ``module.name``; an organisation's choice is kept under it.
    code: str
    label: str
    shape: ReportShape
    #: The dashboard it is also drawn on; empty for none.
    dashboard: str = ""
    #: Its figures for a period may be kept as a file on the record of that
    #: period (a closed month). Never a report with a line per person. Whoever
    #: may read that record can then read the figures.
    keeps: bool = False


@dataclass(frozen=True, slots=True)
class LayoutExample:
    """A file layout a module shows how to use: columns in their order, their
    headings and the file's form. It is data, never a coded file, and is used by
    nobody until an administrator copies it, previews and publishes the copy."""

    #: ``module.name``.
    code: str
    label: str
    #: The data object, or the file kind, it lays out.
    data: str
    #: Each as a saved layout's column: ``{"heading": ..., "sources":
    #: [{"field": ...} or {"text": ...}], ...}``.
    columns: tuple[Mapping[str, Any], ...]
    file_type: str = "csv"
    delimiter: str = ","
    heading: bool = True

    def __post_init__(self) -> None:
        module, _, name = self.code.partition(".")
        if not (module and name and self.label.strip() and self.columns):
            raise ValueError(f"layout example {self.code!r} is not complete")
        if self.file_type not in ("csv", "xlsx"):
            raise ValueError(f"layout example {self.code!r}: csv or xlsx")

    def spec(self, name: str) -> dict[str, Any]:
        """The draft a copy called ``name`` starts from."""
        return {
            "data": self.data,
            "name": name,
            "file_type": self.file_type,
            "delimiter": self.delimiter,
            "heading": self.heading,
            "columns": [dict(column) for column in self.columns],
        }


__all__ = ["REPORTS_POINT", "ReportDefinition", "ReportShape", "Total"]
