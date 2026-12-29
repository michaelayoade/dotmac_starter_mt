"""A record's number, declared on the field that holds it.

    number: Mapped[str] = numbered("Number", series="sales_order", prefix="SO")

The record's create road gives the number, in the record's own transaction.
The field is never on a form and never changed. Who counts is installed once, by
composing ``dotmac_numbering.definitions``; without it a numbered record is
refused, never saved without its number."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import NUMBER_RULE as _RULE
from dotmac_kernel.doctype import text
from dotmac_kernel.needed_ports import PortNotFilled

#: A list, a page, a search and a file; never a form, a load or a change.
_SHOWN = Use.LIST | Use.PAGE | Use.SEARCH | Use.SORT | Use.FILE


@dataclass(frozen=True, slots=True)
class NumberRule:
    """The series a field takes its numbers from, and the format it starts with.
    A series that exists keeps the format its administrator gave it."""

    series: str
    label: str
    prefix: str = ""
    min_digits: int = 6
    include_year: bool = False
    include_month: bool = False
    reset_policy: str = "never"


#: Set on a column a command fills from a series (``takes_number``).
_TAKEN = "dotmac_number_taken"
#: A number is being given to a field that says it takes one.
_DECLARED: ContextVar[bool] = ContextVar("dotmac_number_declared", default=False)

Giver = Callable[[Session, UUID, sa.Column, NumberRule, UUID], str]
_rules: dict[str, NumberRule] = {}
_giver: list[Giver] = []
_given_by: list[str] = []
_by_command: dict[str, Callable[[], bool]] = {}


def numbered(
    label: str,
    *,
    series: str,
    prefix: str = "",
    min_digits: int = 6,
    include_year: bool = False,
    include_month: bool = False,
    reset_policy: str = "never",
    length: int = 80,
    uses: Use = _SHOWN,
) -> Any:
    """A field that holds the record's number. The module adds the unique
    constraint over ``(tenant_id, <this column>)`` to its table."""
    if uses & (Use.CREATE | Use.CHANGE):
        raise ValueError("a number is never typed")
    rule = NumberRule(
        series,
        label,
        prefix,
        min_digits,
        include_year,
        include_month,
        reset_policy,
    )
    if _rules.setdefault(series, rule) != rule:
        raise ValueError(f"series {series!r} is declared twice, differently")
    made = text(label, length, uses=uses, fixed=True)
    made.column.info[_RULE] = rule
    return made


def takes_number(
    label: str, rule: NumberRule, *, length: int = 80, uses: Use = _SHOWN
) -> Any:
    """A field a command fills from the series ``rule`` (`series_rule`) through
    `give_one`: it says so, and its value is a document number like any other."""
    if uses & (Use.CREATE | Use.CHANGE):
        raise ValueError("a number is never typed")
    made = text(label, length, uses=uses, fixed=True)
    made.column.info[_TAKEN] = rule
    return made


def is_number(column: sa.Column) -> bool:
    """The field says it holds a number of a series."""
    return _RULE in column.info or _TAKEN in column.info


def giving_declared() -> bool:
    return _DECLARED.get()


@contextmanager
def _declared_giving(declared: bool) -> Iterator[None]:
    token = _DECLARED.set(declared)
    try:
        yield
    finally:
        _DECLARED.reset(token)


def declared_rules() -> tuple[NumberRule, ...]:
    return tuple(_rules.values())


def series_rule(
    label: str, *, series: str, prefix: str = "", min_digits: int = 6
) -> NumberRule:
    """A series for a number a module asks for by command, beside the fields
    declared `numbered`. It shows on the series page like theirs."""
    rule = NumberRule(series, label, prefix, min_digits)
    if _rules.setdefault(series, rule) != rule:
        raise ValueError(f"series {series!r} is declared twice, differently")
    return rule


def give_one(
    db: Session,
    tenant_id: UUID,
    column: sa.Column,
    rule: NumberRule,
    record_id: UUID,
) -> str:
    """One number of ``rule`` for ``column``; the same ``record_id`` is answered
    the same. Refused where nothing gives numbers."""
    if not _giver:
        raise RuntimeError(f"{column.table.name}: nothing composed gives numbers")
    with _declared_giving(is_number(column)):
        return _giver[0](db, tenant_id, column, rule, record_id)


def number_columns(table: sa.Table) -> list[tuple[sa.Column, NumberRule]]:
    return [(c, c.info[_RULE]) for c in table.columns if _RULE in c.info]


def install_giver(giver: Giver, *, module: str) -> None:
    """``module``: the one that has to be composed for numbers to be given."""
    _giver[:] = [giver]
    _given_by[:] = [module]


def giver_module() -> str:
    """The module that gives the numbers; "" where nothing here gives any."""
    return _given_by[0] if _given_by else ""


def needs_numbers(module: str, wanted: Callable[[], bool]) -> None:
    """``module`` takes numbers by command, for no record it declares, while
    ``wanted`` says so."""
    _by_command[module] = wanted


def takes_numbers(manifest: Any) -> bool:
    """Whether a record of this module gets a number from the giver."""
    from dotmac_kernel.doctype_resource import resource_of  # it imports this file

    records = getattr(manifest, "records", None)
    if records is None:  # nothing a number could be given for
        return False
    wanted = _by_command.get(manifest.code)
    if wanted is not None and wanted():
        return True
    return any(
        is_number(column)
        for record in records
        if (held := resource_of(record.list_code)) is not None
        for column in held.model.__table__.columns
    )


def check_numbers(manifests: Iterable[Any]) -> None:
    """Refuse to start where a module's records take numbers and nothing
    composed gives them: the first save would stop otherwise."""
    composed = list(manifests)
    if _given_by and _given_by[0] in {m.code for m in composed}:
        return
    waiting = sorted(m.code for m in composed if takes_numbers(m))
    if waiting:
        raise PortNotFilled(
            "Numbering is not composed, and these modules number their records: "
            + ", ".join(waiting)
        )


def give_numbers(
    db: Session, tenant_id: UUID, table: sa.Table, record_id: UUID
) -> dict[str, str]:
    """Column name to the number of the record ``record_id``; empty for a table
    without one. Asked again for the same record it answers the same."""
    columns = number_columns(table)
    if columns and not _giver:
        raise RuntimeError(f"{table.name}: nothing is composed that gives numbers")
    with _declared_giving(True):
        return {
            column.name: _giver[0](db, tenant_id, column, rule, record_id)
            for column, rule in columns
        }


__all__ = [
    "NumberRule",
    "check_numbers",
    "declared_rules",
    "give_numbers",
    "give_one",
    "giver_module",
    "giving_declared",
    "install_giver",
    "is_number",
    "needs_numbers",
    "number_columns",
    "numbered",
    "series_rule",
    "takes_number",
    "takes_numbers",
]
