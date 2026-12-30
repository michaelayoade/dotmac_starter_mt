"""What a stored file layout may say, and how it becomes the kernel's
``ExportLayout``. Pure: no database, no request.

A layout names fields and fixed text, never values. A column takes the first of
its sources that is filled; its format comes from a fixed list; nothing is cut or
rounded, a value that does not fit refuses the file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Final

from dotmac_kernel.dataset_export import (
    LINE_VALUES,
    ExportLayout,
    LayoutColumn,
    line_values,
)
from dotmac_kernel.datasets import ColumnType, Dataset, SourceColumn, shown_word
from dotmac_kernel.tabular import TabularRefused, check_separator

from dotmac_reporting.errors import LayoutRefused, ReportingRefused

DATE_PATTERNS: Final = {
    "day_month_year": "%d/%m/%Y",
    "day-month-year": "%d-%m-%Y",
    "month_day_year": "%m/%d/%Y",
    "year-month-day": "%Y-%m-%d",
    "day-mon-year": "%d-%b-%Y",
    "compact": "%Y%m%d",
    "month-year": "%m%Y",
}
#: Excel number formats by name only: a typed one can show another amount than
#: the cell holds.
EXCEL_FORMATS: Final = {
    "text": "@",
    "whole": "0",
    "two_decimals": "0.00",
    "grouped": "#,##0.00",
    "date": "dd/mm/yyyy",
    "two_decimals_red": "0.00;[Red]0.00",
    "date_or_text": "dd/mm/yyyy;@",
}
EMPTY_RULES: Final = ("yes", "warn", "no")
_CODE: Final = re.compile(r"[a-z][a-z0-9_.-]{0,119}")
_FIELD_IN_TEXT: Final = re.compile(r"\{([A-Za-z0-9_]+)\}")
_NUMBERS: Final = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
_TEXT_OPTIONS: Final = ("zeros", "capitals", "without", "max_length", "excel_text")
_EXACT_OPTIONS: Final = ("zeros", "decimals", "excel_format")
_MOST_COLUMNS: Final = 200
_LONGEST: Final = 500


@dataclass(frozen=True, slots=True)
class Target:
    """What a layout is for: a data object, or a file kind that data feeds."""

    code: str
    label: str
    fields: tuple[SourceColumn, ...]
    #: The fields carried exactly (a file kind's).
    exact: tuple[str, ...] = ()
    #: The data object, whose filters a layout may fix; ``None`` for a kind.
    dataset: Dataset | None = None


def _refuse(why: str, at: str = "") -> LayoutRefused:
    return LayoutRefused(why, at)


def _text(value: object, what: str, *, longest: int = _LONGEST, at: str = "") -> str:
    if not isinstance(value, str) or len(value) > longest:
        raise _refuse(f"{what}: give text of at most {longest} characters", at)
    return value


def _whole(value: object, what: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _refuse(f"{what}: a whole number from {low} to {high}")
    return value


def _source(
    raw: object,
    fields: Mapping[str, SourceColumn],
    at: str,
    exact: tuple[str, ...] = (),
) -> dict:
    if not isinstance(raw, Mapping) or len(raw) != 1:
        raise _refuse(f"{at}: a source is a field, a text or the line number")
    ((kind, value),) = raw.items()
    if kind == "field":
        if value not in fields:
            raise _refuse(f"{at}: this data has no such field")
        return {"field": value}
    if kind == "text":
        text = _text(value, at)
        rest = _FIELD_IN_TEXT.sub("", text)
        unknown = set(_FIELD_IN_TEXT.findall(text)) - set(fields)
        if unknown or "{" in rest or "}" in rest:
            usable = ", ".join(f"{{{name}}}" for name in fields if name not in exact)
            raise _refuse(
                f"{at}: the text names a field this data does not have; "
                f"in braces only {usable}"
            )
        if not text:
            raise _refuse(f"{at}: give the text")
        return {"text": text}
    if kind == "line" and value is True:
        return {"line": True}
    raise _refuse(f"{at}: a source is a field, a text or the line number")


def field_labels(target: Target | None) -> dict[str, str]:
    """Each field's words; two of the same words carry the field's name too."""
    labels = {
        item.name: item.label or item.name.replace("_", " ").capitalize()
        for item in (target.fields if target else ())
    }
    said = list(labels.values())
    return {
        name: f"{label} ({name})" if said.count(label) > 1 else label
        for name, label in labels.items()
    }


def _column(raw: object, target: Target, place: int) -> dict:
    at = f"column {place}"
    fields = {item.name: item for item in target.fields}
    if not isinstance(raw, Mapping):
        raise _refuse(f"{at}: not a column")
    known = {
        "heading",
        "sources",
        "empty",
        "date",
        "width",
        *_TEXT_OPTIONS,
        *_EXACT_OPTIONS,
    }
    if set(raw) - known:
        raise _refuse(f"{at}: not an option of a column")
    sources = raw.get("sources")
    if not isinstance(sources, Sequence) or not 1 <= len(sources) <= 4:
        raise _refuse(f"{at}: choose what the column holds")
    out: dict[str, Any] = {
        "heading": _text(raw.get("heading", ""), f"{at}, heading"),
        "sources": [_source(item, fields, at, target.exact) for item in sources],
    }
    order = [{"field": 0, "text": 1, "line": 2}[next(iter(s))] for s in out["sources"]]
    named = [item["field"] for item in out["sources"] if "field" in item]
    if order != sorted(order) or len(named) > 2 or len(order) - len(named) > 2:
        raise _refuse(f"{at}: up to two fields, then a text, then the line number")
    if len(set(order) - {0}) != len(order) - len(named):
        raise _refuse(f"{at}: one text and one line number at most")
    kinds = {fields[name].type for name in named}
    empty = raw.get("empty", "yes")
    if empty not in EMPTY_RULES:
        raise _refuse(f"{at}: may be empty is yes, warn or no")
    if empty != "yes":
        out["empty"] = empty
    if raw.get("zeros") is not None:
        out["zeros"] = _whole(raw["zeros"], f"{at}, leading zeros", 1, 64)
    if raw.get("max_length") is not None:
        out["max_length"] = _whole(raw["max_length"], f"{at}, length", 1, _LONGEST)
    if raw.get("capitals"):
        out["capitals"] = True
    if raw.get("excel_text"):
        out["excel_text"] = True
    if raw.get("without"):
        out["without"] = _text(raw["without"], f"{at}, characters", longest=20)
    if raw.get("decimals") is not None:
        if not kinds or not kinds <= set(_NUMBERS) or len(named) != len(sources):
            raise _refuse(f"{at}: decimals are for numbers and amounts")
        out["decimals"] = _whole(raw["decimals"], f"{at}, decimals", 0, 4)
    if raw.get("date"):
        if not kinds <= {ColumnType.DATE, ColumnType.DATETIME} or not kinds:
            raise _refuse(f"{at}: a date pattern is for dates")
        if raw["date"] not in DATE_PATTERNS:
            raise _refuse(f"{at}: not a date pattern")
        out["date"] = raw["date"]
    if raw.get("excel_format"):
        if raw["excel_format"] not in EXCEL_FORMATS:
            raise _refuse(f"{at}: not a number format")
        out["excel_format"] = raw["excel_format"]
    if raw.get("width") is not None:
        out["width"] = _whole(raw["width"], f"{at}, width", 1, 255)
    return out


def _exact_rule(columns: list[dict], target: Target) -> None:
    """A key field (account number, amount, bank code) stands once, alone, as
    itself: no fixed text, replacement or left out characters, never empty."""
    labels = {item.name: item.label for item in target.fields}
    for name in target.exact:
        label = labels.get(name) or name.replace("_", " ").capitalize()
        uses = [
            (place, column)
            for place, column in enumerate(columns, 1)
            for source in column["sources"]
            if source.get("field") == name
            or f"{{{name}}}" in str(source.get("text", ""))
        ]
        where = f"column:{uses[0][0]}" if uses else "columns"
        if len(uses) != 1 or uses[0][1]["sources"] != [{"field": name}]:
            raise _refuse(f"{label} needs its own column", where)
        column = uses[0][1]
        changed = sorted(set(column) & {"capitals", "without", "excel_text", "date"})
        if changed:
            raise _refuse(f"{label}: is written as it is, without {changed[0]}", where)
        column["empty"] = "no"


def _free_lines(out: Mapping[str, Any], target: Target) -> None:
    """A file kind's receiver reads lines as payments: no line written above
    the data may look like one, and no fixed text may split a line."""
    if not target.exact:
        return
    csv_mark = out["delimiter"] if out["file_type"] == "csv" else ""

    def splits(text: str) -> bool:
        return bool(csv_mark and csv_mark in text) or len(f"{text}.".splitlines()) > 1

    for n, column in enumerate(out["columns"], 1):
        if any(splits(source.get("text", "")) for source in column["sources"]):
            raise _refuse(
                f"column {n}, fixed text: no separator and no second line here",
                f"column:{n}",
            )
    keys = {
        place
        for place, column in enumerate(out["columns"])
        if column["sources"][0].get("field") in target.exact
    }
    lines = [
        (f"line above {n}, column {{}}", line, "above")
        for n, line in enumerate(out["above"], 1)
    ]
    if out["heading"]:
        headings = [column["heading"] for column in out["columns"]]
        lines.append(("column {}, heading", headings, ""))
    for said, line, field in lines:
        for place, cell in enumerate(line):
            at = field or f"column:{place + 1}"
            if splits(cell):
                raise _refuse(
                    f"{said.format(place + 1)}: no separator and no second line here",
                    at,
                )
            if place in keys and line_values(cell):
                raise _refuse(
                    f"{said.format(place + 1)}: nothing of the period over a key field",
                    at,
                )
            # A heading in words may give a length; one of figures alone, and
            # any line above, could be read as a payment.
            worded = not field and any(c.isalpha() for c in cell)
            if place in keys and not worded and any(c.isnumeric() for c in cell):
                raise _refuse(
                    f"{said.format(place + 1)}: no digits over a key field", at
                )


def canonical(raw: Mapping[str, Any], target: Target) -> dict[str, Any]:
    """``raw`` checked against ``target``, in the form that is stored; else
    :class:`ReportingRefused` saying which part is wrong."""
    if raw.get("data") != target.code:
        raise _refuse("choose what the file is for", "data")
    name = _text(raw.get("name") or "", "name", longest=200, at="name")
    name = " ".join(name.split())
    # An unseen character would let two layouts look to have one name.
    if not name or len(name) > 120 or not name.isprintable():
        raise _refuse("give the layout a name of at most 120 characters", "name")
    file_type = raw.get("file_type")
    if file_type not in ("csv", "xlsx"):
        raise _refuse("the file type is csv or xlsx", "file_type")
    columns = raw.get("columns")
    if not isinstance(columns, Sequence) or not 1 <= len(columns) <= _MOST_COLUMNS:
        raise _refuse("a layout needs a column", "columns")
    try:
        delimiter = check_separator(raw.get("delimiter") or ",")
    except (ValueError, TypeError):
        raise _refuse("not a separator", "delimiter") from None
    above = raw.get("above") or []
    if not isinstance(above, Sequence) or len(above) > 20:
        raise _refuse("at most 20 lines above the heading", "above")
    lines = [[_text(c, "a line above", at="above") for c in line] for line in above]
    dated = target.dataset is None or target.dataset.dated
    for n, line in enumerate(lines, 1):
        for cell in line:
            names = line_values(cell)
            rest = cell
            for value in names:
                rest = rest.replace(f"{{{value}}}", "")
            if "{" in rest or "}" in rest:
                usable = ", ".join(f"{{{value}}}" for value in LINE_VALUES)
                raise _refuse(
                    f"line above {n}: no field can stand here; in braces only {usable}",
                    "above",
                )
            if not dated and set(names) - {"organisation"}:
                raise _refuse(f"line above {n}: this data has no period", "above")
    checked = []
    for n, item in enumerate(columns, 1):
        try:
            checked.append(_column(item, target, n))
        except ReportingRefused as refused:
            raise _refuse(str(refused), f"column:{n}") from None
    out = {
        "data": target.code,
        "name": name,
        "file_type": file_type,
        "delimiter": delimiter,
        "heading": bool(raw.get("heading", True)),
        "above": lines,
        "sheet_name": _text(
            raw.get("sheet_name") or "Sheet1", "sheet", longest=31, at="sheet_name"
        ),
        "filename": _text(
            raw.get("filename") or "", "file name", longest=100, at="filename"
        ),
        "as_given_reason": _text(
            raw.get("as_given_reason") or "", "reason", at="as_given_reason"
        ).strip(),
        "columns": checked,
    }
    fixed = raw.get("filters") or {}
    if not isinstance(fixed, Mapping):
        raise _refuse("filters: a name and a value each")
    chosen = {}
    for name, value in fixed.items():
        if target.dataset is None or name not in {
            f.name for f in target.dataset.filters
        }:
            raise _refuse("not a filter of this data", f"f.{name}")
        value = _text(value, "a filter", longest=200, at=f"f.{name}")
        if not value:
            continue
        if not target.dataset.filter_recorded(name):
            raise _refuse(
                f"filter {name}: its value may be private, so no layout fixes it",
                f"f.{name}",
            )
        if target.dataset.filter_refusal(name, value):
            raise _refuse(f"filter {name}: not a value of it", f"f.{name}")
        chosen[name] = value
    out["filters"] = chosen
    if file_type != "csv" and any(c.get("excel_text") for c in out["columns"]):
        raise _refuse(
            "text kept by Excel is for CSV; a workbook keeps text as it is", "columns"
        )
    if any(len(line) > len(out["columns"]) for line in out["above"]):
        raise _refuse("a line above is wider than the file", "above")
    _exact_rule(out["columns"], target)
    _free_lines(out, target)
    return out


def _decimals(value: object, places: int, at: str) -> Decimal:
    """``value`` with exactly ``places`` decimals; more are refused, never
    rounded."""
    try:
        with localcontext() as context:
            context.prec = 60
            number = Decimal(str(value))
            result = number.quantize(Decimal(1).scaleb(-places))
            if not number.is_finite() or result != number:
                raise TabularRefused(f"{at}: more than {places} decimals")
    except InvalidOperation:
        raise TabularRefused(f"{at}: not a number this file can hold") from None
    # Never "-0.00".
    return result.copy_abs() if result == 0 else result


def _plain_text(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _blank(value: object, empty: str) -> bool:
    """Nothing to write; where a column needs a value, spaces are nothing."""
    if empty == "no" and isinstance(value, str):
        return not value.strip()
    return value in (None, "")


def _built(
    spec: Mapping[str, Any],
    fields: Mapping[str, SourceColumn],
    place: int,
    warnings: list[str],
) -> LayoutColumn:
    sources = spec["sources"]
    names: list[str] = []
    for source in sources:
        if "field" in source:
            names.append(source["field"])
        names += _FIELD_IN_TEXT.findall(source.get("text", ""))
    names = list(dict.fromkeys(names))
    number_format = EXCEL_FORMATS.get(spec.get("excel_format", ""))
    width = spec.get("width")
    options = set(spec) - {"heading", "sources", "excel_format", "width"}
    one_field = len(sources) == 1 and "field" in sources[0]
    # Text kept by Excel alone is still the field as it is, so it is read back
    # against the data.
    if one_field and not options - {"excel_text"}:
        return LayoutColumn(
            spec["heading"],
            tuple(names),
            None,
            number_format,
            width=width,
            kept_by_excel="excel_text" in spec,
        )
    empty = spec.get("empty", "yes")

    def rule(row: Mapping[str, object], number: int) -> object:
        at = f"row {number}, column {place}"

        def nothing() -> None:
            if empty == "no":
                named = ", ".join(fields[name].label or name for name in names)
                about = f" ({named})" if named else ""
                raise TabularRefused(f"{at}{about}: nothing to write")
            if empty == "warn":
                warnings.append(f"{at}: empty")

        value: object = None
        for source in sources:
            if "field" in source:
                column = fields[source["field"]]
                value = row[source["field"]]
                if column.type in (ColumnType.CHOICE, ColumnType.BOOLEAN):
                    value = shown_word(column, value)
            elif "line" in source:
                value = number
            else:
                value = _FIELD_IN_TEXT.sub(
                    lambda found: _plain_text(
                        "" if row[found[1]] is None else row[found[1]]
                    ),
                    source["text"],
                )
            if not _blank(value, empty):
                break
        if _blank(value, empty):
            nothing()
            return None
        if "decimals" in spec:
            value = _decimals(value, spec["decimals"], at)
        if "date" in spec and isinstance(value, date):
            value = value.strftime(DATE_PATTERNS[spec["date"]])
        if not set(spec) & set(_TEXT_OPTIONS):
            return value
        text = _plain_text(value)
        if "without" in spec:
            text = "".join(c for c in text if c not in spec["without"])
            if _blank(text, empty):
                nothing()
                return text
        if "capitals" in spec:
            text = text.upper()
        if "zeros" in spec:
            text = text.zfill(spec["zeros"])
        if "max_length" in spec and len(text) > spec["max_length"]:
            raise TabularRefused(f"{at}: longer than {spec['max_length']} characters")
        return text

    kind: ColumnType | None = None
    if not set(spec) & {*_TEXT_OPTIONS, "date"}:
        if all("line" in item for item in sources):
            kind = ColumnType.INTEGER
        elif all("field" in item for item in sources):
            found = {fields[name].type for name in names}
            if len(found) == 1:
                (kind,) = found
                if kind in (ColumnType.CHOICE, ColumnType.BOOLEAN):
                    kind = None
    return LayoutColumn(
        spec["heading"],
        tuple(names),
        rule,
        number_format,
        width=width,
        type=kind,
        kept_by_excel="excel_text" in spec,
    )


def export_layout(
    code: str,
    version: int,
    spec: Mapping[str, Any],
    target: Target,
    warnings: list[str],
) -> ExportLayout:
    """A stored (canonical) spec as the kernel's layout. Cells left empty under
    "warn" are added to ``warnings`` as the file is written."""
    if not _CODE.fullmatch(code):
        raise _refuse("a layout code is lowercase letters, digits, . _ -", "code")
    fields = {item.name: item for item in target.fields}
    return ExportLayout(
        code,
        version,
        data=spec["data"],
        file_type=spec["file_type"],
        columns=tuple(
            _built(column, fields, place, warnings)
            for place, column in enumerate(spec["columns"], 1)
        ),
        delimiter=spec["delimiter"],
        heading=spec["heading"],
        above=tuple(tuple(line) for line in spec["above"]),
        sheet_name=spec["sheet_name"],
        filename=spec["filename"],
        as_given_reason=spec["as_given_reason"],
    )


def differences(
    old: Mapping[str, Any] | None,
    new: Mapping[str, Any],
    target: Target | None,
    words: Mapping[str, str],
    *,
    hidden: frozenset[str] = frozenset(),
) -> list[str]:
    """What changed from ``old`` to ``new``, in words. A fixed filter named in
    ``hidden`` (the reader may not see its field) is not told."""
    if old is None:
        return [words["layout_first"]]
    labels = field_labels(target)

    def told(spec: Mapping[str, Any], key: str) -> object:
        if key != "filters":
            return spec[key]
        return {k: v for k, v in spec[key].items() if k not in hidden}

    def holds(column: Mapping[str, Any]) -> str:
        parts = []
        for source in column["sources"]:
            if "field" in source:
                parts.append(labels.get(source["field"], source["field"]))
            elif "text" in source:
                parts.append(f'"{source["text"]}"')
            else:
                parts.append(words["line_number"])
        return f" {words['otherwise']} ".join(parts)

    def options(column: Mapping[str, Any]) -> str:
        named = [
            f"{key.replace('_', ' ')} {column[key]}"
            for key in sorted(set(column) - {"heading", "sources"})
        ]
        return ", ".join(named) or words["none"]

    out = []
    for key in (
        "name",
        "data",
        "file_type",
        "delimiter",
        "heading",
        "above",
        "sheet_name",
        "filename",
        "as_given_reason",
        "filters",
    ):
        was_, now_ = told(old, key), told(new, key)
        if was_ != now_:
            out.append(f"{words['layout_' + key]}: {was_} → {now_}")
    before, after = old["columns"], new["columns"]
    for place in range(max(len(before), len(after))):
        at = f"{words['column']} {place + 1}"
        if place >= len(before):
            out.append(f"{at}: {words['added']} {holds(after[place])}")
        elif place >= len(after):
            out.append(f"{at}: {words['removed']} {holds(before[place])}")
        else:
            was, now = before[place], after[place]
            if holds(was) != holds(now):
                out.append(f"{at}: {holds(was)} → {holds(now)}")
            if was["heading"] != now["heading"]:
                out.append(
                    f"{at}, {words['heading']}: {was['heading']} → {now['heading']}"
                )
            if options(was) != options(now):
                out.append(f"{at}: {options(was)} → {options(now)}")
    return out


__all__ = [
    "DATE_PATTERNS",
    "EMPTY_RULES",
    "EXCEL_FORMATS",
    "Target",
    "canonical",
    "differences",
    "export_layout",
]
