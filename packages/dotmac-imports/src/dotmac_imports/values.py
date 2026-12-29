"""A cell of a file is read for certain, or its row is refused.

The strict reading by type is the kernel's (`dotmac_kernel.field_values`), the
same a form uses; a kind receives its one written form. Only what concerns
files is here: the workbook's markers, spreadsheet errors and the statuses a
file may never set.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Final

from dotmac_kernel.field_values import (
    DATE_ORDERS,
    DECIMAL_SIGNS,
    Formats,
    ValueRefused,
    read_value,
)
from dotmac_kernel.money import registered_currency

from dotmac_imports.contracts import (
    FORBIDDEN_STATUSES,
    FieldSet,
    FieldSpec,
    ImportIssue,
    normalize_column,
)

#: What the workbook reader writes for a cell no field may take.
FORMULA_CELL: Final = "#FORMULA!"
#: A number cell in a field that keeps what was typed (an ID, a code, a phone).
NUMBER_CELL: Final = "#NUMBER!"
#: A number longer than Excel can hold exactly.
DAMAGED_CELL: Final = "#DAMAGED!"
_EXCEL_ERRORS: Final = frozenset(
    {
        "#NULL!",
        "#DIV/0!",
        "#VALUE!",
        "#REF!",
        "#NAME?",
        "#NUM!",
        "#N/A",
        "#GETTING_DATA",
        "#SPILL!",
        "#CALC!",
    }
)


def formats_of(stored: Mapping[str, str] | None) -> Formats:
    """A run's stored formats."""
    given = stored or {}
    return Formats(given.get("date", "iso"), given.get("decimal", "point"))


def _refuse_state() -> None:
    raise ValueRefused(
        "status_not_from_a_file",
        "a file cannot mark something approved, posted, paid or cleared, or set "
        "a state a new record cannot start with",
    )


def _refuse_forbidden(text: str) -> None:
    if normalize_column(text) in FORBIDDEN_STATUSES:
        _refuse_state()


def parse_value(spec: FieldSpec, text: str, formats: Formats) -> str:
    """The one written form of a cell, or `ValueRefused`."""
    if text == FORMULA_CELL:
        raise ValueRefused(
            "formula_cell", "this cell holds a formula; paste its value instead"
        )
    if text == NUMBER_CELL:
        raise ValueRefused(
            "number_cell",
            "Excel holds this as a number and may have changed it; set the column "
            "to text and type the original again",
        )
    if text == DAMAGED_CELL:
        raise ValueRefused(
            "number_damaged",
            "Excel has cut this long number; set the column to text and type the "
            "original again",
        )
    if text.upper() in _EXCEL_ERRORS:
        raise ValueRefused("error_cell", "this cell holds a spreadsheet error")
    if spec.holds_state:
        _refuse_forbidden(text)
    value = read_value(
        spec.value_type,
        text,
        formats,
        # A blank required text stays with the kind's own check.
        required=spec.required and spec.value_type != "text",
        decimals=spec.decimals,
        choices=spec.choices,
        choice_words=spec.choice_words,
    )
    # What the file's word stands for decides, not the word.
    if spec.holds_state:
        _refuse_forbidden(value)
        starts = {normalize_column(v) for v in spec.starts}
        if value and normalize_column(value) not in starts:
            _refuse_state()
    elif spec.value_type == "choice" and spec.state is None:
        _refuse_forbidden(value)
    if value and (spec.least is not None or spec.most is not None):
        number = Decimal(value)
        if (spec.least is not None and number < spec.least) or (
            spec.most is not None and number > spec.most
        ):
            raise ValueRefused("out_of_range", "the number is outside what is allowed")
    return value


def _check_decimals(value: str, code: str) -> None:
    """An amount in a currency the row names. A currency nobody registered is
    refused: its decimals would be a guess."""
    found = registered_currency(code)
    if found is None:
        raise ValueRefused("unknown_currency", "not a currency this system knows")
    places = found.minor_units
    if len(value.partition(".")[2]) > places:
        raise ValueRefused(
            "too_many_decimals", f"at most {places} decimals; nothing is rounded"
        )


def read_row(
    fields: FieldSet,
    row: Mapping[str, str],
    formats: Formats,
    *,
    number: int,
    find: Callable[[str, str], str] | None = None,
) -> tuple[dict[str, str], tuple[ImportIssue, ...]]:
    """A row in its written form, and why it is refused, if it is.

    A refused cell keeps its text in the returned row, so two different rows
    never look the same.
    """
    specs = {spec.name: spec for spec in fields.fields}
    read = dict(row)
    issues: list[ImportIssue] = []
    for name, text in row.items():
        spec = specs.get(name)
        if spec is None:
            continue
        try:
            value = parse_value(spec, text, formats)
            if spec.record is not None and value:
                if find is None:
                    raise ValueRefused("record_not_found", "no such record")
                value = find(spec.record, value)
            if spec.currency_field and value:
                code = row.get(spec.currency_field, "").strip()
                _check_decimals(value, code or spec.currency or "")
            read[name] = value
        except ValueRefused as refused:
            issues.append(
                ImportIssue(refused.code, refused.message, field=name, row=number)
            )
    return read, tuple(issues)


__all__ = [
    "DAMAGED_CELL",
    "DATE_ORDERS",
    "DECIMAL_SIGNS",
    "FORBIDDEN_STATUSES",
    "FORMULA_CELL",
    "NUMBER_CELL",
    "Formats",
    "ValueRefused",
    "formats_of",
    "parse_value",
    "read_row",
]
