"""One value read by its type, for forms and files alike."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from dotmac_kernel import field_values
from dotmac_kernel.field_values import Formats, ValueRefused, read_value

POINT = Formats("dmy", "point")
COMMA = Formats("dmy", "comma")


def refused(value_type: str, text: str, formats: Formats = POINT, **say) -> str:
    with pytest.raises(ValueRefused) as caught:
        read_value(value_type, text, formats, **say)
    if text:
        assert text not in caught.value.message
    return caught.value.code


@pytest.mark.parametrize(
    ("text", "formats", "written"),
    [
        ("1,234.50", POINT, "1234.50"),
        ("-0.05", POINT, "-0.05"),
        ("0012", POINT, "12"),
        ("1.234,50", COMMA, "1234.50"),
    ],
)
def test_money_is_read_exactly(text: str, formats: Formats, written: str) -> None:
    assert read_value("money", text, formats, decimals=2) == written


@pytest.mark.parametrize(
    "text",
    [
        "1.234,50",
        "12,34.00",
        "(12)",
        "N12",
        "12-",
        "+12",
        "1e3",
        "NaN",
        " 12",
        "\uff11\uff12",
    ],
)
def test_an_unclear_number_is_refused(text: str) -> None:
    assert refused("decimal", text) == "invalid_number"


def test_nothing_is_rounded() -> None:
    assert refused("money", "1.005", decimals=2) == "too_many_decimals"
    assert refused("integer", "1.0") == "too_many_decimals"


def test_a_date_follows_the_chosen_order() -> None:
    assert read_value("date", "02/03/2026", POINT) == "2026-03-02"
    assert read_value("date", "02/03/2026", Formats("mdy")) == "2026-02-03"
    assert read_value("date", "2026-03-02", Formats("mdy")) == "2026-03-02"
    assert read_value("datetime", "2026-03-02 14:05", POINT) == "2026-03-02T14:05:00"


@pytest.mark.parametrize(
    "text", ["02/03/26", "31/02/2026", "02/03-2026", "March 2", "46000"]
)
def test_an_unclear_date_is_refused(text: str) -> None:
    assert refused("date", text) == "invalid_date"


def test_without_an_order_only_year_first_is_read() -> None:
    assert refused("date", "02/03/2026", Formats()) == "invalid_date"


def test_a_blank_is_never_filled_in() -> None:
    for value_type in ("text", "date", "money", "boolean"):
        assert read_value(value_type, "", POINT) == ""
        assert refused(value_type, "", required=True) == "value_required"


def test_yes_no_and_choice() -> None:
    assert read_value("boolean", "Yes", POINT) == "true"
    assert read_value("boolean", "0", POINT) == "false"
    assert refused("boolean", "maybe") == "invalid_yes_no"
    said = {"choices": ("m", "y"), "choice_words": (("m", "Monthly"),)}
    assert read_value("choice", "monthly", POINT, **said) == "m"
    assert read_value("choice", "Y", POINT, **said) == "y"
    assert refused("choice", "weekly", **said) == "unknown_choice"


def test_text_and_reference_stay_as_given() -> None:
    assert read_value("text", "007", POINT) == "007"
    assert read_value("reference", "A-1", POINT) == "A-1"


def test_an_unknown_type_or_format_is_an_error() -> None:
    with pytest.raises(ValueError, match="value type"):
        read_value("colour", "red", POINT)
    with pytest.raises(ValueError, match="date order"):
        Formats("ymd")


def test_the_kernel_reader_imports_no_module() -> None:
    tree = ast.parse(Path(field_values.__file__).read_text())
    named = [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ] + [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [name for name in named if name.startswith("dotmac_")]
