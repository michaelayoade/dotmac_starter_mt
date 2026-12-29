"""What a file layout may say, and what its columns write. No database."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.tabular import TabularRefused
from dotmac_reporting.errors import ReportingRefused
from dotmac_reporting.layout_spec import Target, canonical, differences, export_layout
from dotmac_reporting.layouts import read_token
from dotmac_reporting.words import words_for

FIELDS = (
    SourceColumn("account", label="Account", example="0000000000"),
    SourceColumn("amount", ColumnType.MONEY, "Amount", example=Decimal("1")),
    SourceColumn("bank", label="Bank", example="000"),
    SourceColumn("name", label="Name", example="A Person"),
    SourceColumn("nick", label="Nickname", example="x"),
    SourceColumn("due", ColumnType.DATE, "Due", example=date(2000, 1, 31)),
)
PLAIN = Target("pay.payments", "Payments", FIELDS)
BANK = Target("bank_payments", "Bank payments", FIELDS, ("account", "amount", "bank"))
ROW = {
    "account": "0001234567",
    "amount": Decimal("1500.5"),
    "bank": "057",
    "name": "Ada",
    "nick": "",
    "due": date(2026, 1, 31),
}


def col(heading="x", field=None, text=None, line=False, **options):
    sources = [
        {"field": f} for f in ((field,) if isinstance(field, str) else field or ())
    ]
    if text is not None:
        sources.append({"text": text})
    if line:
        sources.append({"line": True})
    return {"heading": heading, "sources": sources, **options}


KEYS = [col(field="account"), col(field="amount"), col(field="bank")]


def spec(*columns, target=PLAIN, **more):
    return {
        "data": target.code,
        "name": "A layout",
        "file_type": "csv",
        "columns": list(columns) or [col(field="name")],
        **more,
    }


def written(column, row=ROW, number=1, warnings=None):
    """The value one stored column gives for ``row``."""
    stored = canonical(spec(column), PLAIN)
    made = export_layout(
        "t", 1, stored, PLAIN, warnings if warnings is not None else []
    ).columns[0]
    if made.cell is None:
        return row[made.fields[0]]
    return made.cell({name: row[name] for name in made.fields}, number)


@pytest.mark.parametrize(
    ("target", "raw", "why"),
    [
        (PLAIN, spec(col(field="salary")), "no such field"),
        (PLAIN, spec(col(text="pay {salary}")), "does not have"),
        (PLAIN, spec(col()), "what the column holds"),
        (PLAIN, spec(col(field="name", decimals=2)), "numbers and amounts"),
        (PLAIN, spec(col(field="name", date="compact")), "for dates"),
        (PLAIN, spec(col(field="name", excel_format="0.000")), "number format"),
        (PLAIN, spec(col(field=("name", "nick", "bank"))), "up to two fields"),
        (PLAIN, spec(col(field="name", colour="red")), "not an option"),
        (PLAIN, spec(delimiter="0"), "separator"),
        (PLAIN, spec(file_type="pdf"), "csv or xlsx"),
        (PLAIN, spec(filters={"area": "x"}), "not a filter"),
        (
            PLAIN,
            {"data": "pay.payments", "name": "x", "file_type": "csv", "columns": []},
            "a column",
        ),
        (BANK, spec(*KEYS[1:], target=BANK), "Account needs its own column"),
        (BANK, spec(*KEYS, KEYS[0], target=BANK), "Account needs its own column"),
        (
            BANK,
            spec(col(field="account", text="0"), *KEYS[1:], target=BANK),
            "Account needs its own column",
        ),
        (
            BANK,
            spec(*KEYS, col(text="ref {amount}"), target=BANK),
            "Amount needs its own column",
        ),
        (
            BANK,
            spec(col(field="account", without="0"), *KEYS[1:], target=BANK),
            "without without",
        ),
        (
            BANK,
            spec(col(field="account", max_length=4), *KEYS[1:], target=BANK),
            None,
        ),
    ],
)
def test_what_a_layout_may_not_say(target, raw, why) -> None:
    if why is None:
        canonical(raw, target)
        return
    with pytest.raises(ReportingRefused, match=why):
        canonical(raw, target)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("0"), "0.00"),
        (Decimal("-0.00"), "0.00"),
        (Decimal("1500.5"), "1500.50"),
        (Decimal("1500.500"), "1500.50"),
        (Decimal("-5"), "-5.00"),
        (Decimal("999999999999999999.99"), "999999999999999999.99"),
    ],
)
def test_two_decimals_are_exact(value, expected) -> None:
    got = written(col(field="amount", decimals=2), {**ROW, "amount": value})
    assert format(got, "f") == expected


@pytest.mark.parametrize("value", ["1500.505", "0.001", "-0.001", "NaN", "1E+90"])
def test_more_decimals_are_refused_never_rounded(value) -> None:
    with pytest.raises(TabularRefused, match="row 7, column 1"):
        written(col(field="amount", decimals=2), {**ROW, "amount": Decimal(value)}, 7)


def test_text_options_never_cut() -> None:
    assert written(col(field="bank", zeros=5)) == "00057"
    assert written(col(field="name", capitals=True)) == "ADA"
    assert written(col(field="account", without="0")) == "1234567"
    with pytest.raises(TabularRefused, match="longer than 2"):
        written(col(field="name", max_length=2))


def test_sources_fill_in_turn_and_empty_follows_the_rule() -> None:
    assert written(col(field=("nick", "name"))) == "Ada"
    assert written(col(field="nick", text="{bank}-{name}")) == "057-Ada"
    assert written(col(line=True), number=4) == 4
    assert written(col(field="due", date="day-mon-year")) == "31-Jan-2026"
    assert written(col(field="nick")) == ""
    warnings: list[str] = []
    assert written(col(field="nick", empty="warn"), warnings=warnings) is None
    assert warnings == ["row 1, column 1: empty"]
    with pytest.raises(TabularRefused, match="nothing to write"):
        written(col(field="nick", empty="no"))


def test_text_kept_by_excel_marks_its_column_only_and_needs_no_reason() -> None:
    raw = spec(col(field="bank", excel_text=True), col(field="name"))
    made = export_layout("t", 1, canonical(raw, PLAIN), PLAIN, [])
    assert [column.kept_by_excel for column in made.columns] == [True, False]
    assert made.as_given_reason == ""
    with pytest.raises(ReportingRefused, match="for CSV"):
        canonical({**raw, "file_type": "xlsx"}, PLAIN)


def test_a_key_field_is_never_empty_and_the_refusal_names_row_and_field() -> None:
    stored = canonical(spec(*KEYS, target=BANK), BANK)
    assert [column["empty"] for column in stored["columns"]] == ["no"] * 3
    made = export_layout("t", 1, stored, BANK, [])
    with pytest.raises(TabularRefused, match=r"row 3, column 1 \(Account\): nothing"):
        made.columns[0].cell({"account": ""}, 3)
    with pytest.raises(TabularRefused, match=r"column 2 \(Amount\)"):
        made.columns[1].cell({"amount": None}, 1)


def test_a_private_field_is_no_fixed_filter() -> None:
    private = Dataset(
        "pay.people",
        "People",
        (SourceColumn("id"), SourceColumn("phone", label="Phone", private=True)),
        "pay.read",
        None,
        (SourceFilter("phone", reads=("phone",)),),
    )
    target = Target("pay.people", "People", private.columns, dataset=private)
    raw = spec(col(field="id"), target=target, filters={"phone": "0"})
    with pytest.raises(ReportingRefused, match="private"):
        canonical(raw, target)


def test_differences_are_said_in_words() -> None:
    words = words_for(None, None, None)
    old = canonical(spec(col("Account", field="account")), PLAIN)
    new = canonical(
        spec(col("Account", field="name"), col("Bank", field="bank")), PLAIN
    )
    assert differences(None, old, PLAIN, words) == ["First version"]
    assert differences(old, new, PLAIN, words) == [
        "Column 1: Account → Name",
        "Column 2: added Bank",
    ]


def test_the_name_is_part_of_what_is_published() -> None:
    assert canonical(spec(name="  Bank   file "), PLAIN)["name"] == "Bank file"
    for name in ("", "   ", "x" * 121, "Bank\u200bfile"):
        with pytest.raises(ReportingRefused, match="name"):
            canonical(spec(name=name), PLAIN)
    words = words_for(None, None, None)
    old, new = canonical(spec(), PLAIN), canonical(spec(name="Other"), PLAIN)
    assert differences(old, new, PLAIN, words) == ["Name: A layout → Other"]


@pytest.mark.parametrize(
    "more",
    [
        {"above": [["9999999999", "5000000.00", "058"]]},
        {"above": [["", "Total 5"]]},
        {"above": [["Batch,9999999999"]]},
        {"above": [["a\nb"]]},
    ],
    ids=["a payment", "an amount", "a separator", "a second line"],
)
def test_a_file_kind_has_no_free_line_that_reads_as_data(more) -> None:
    with pytest.raises(ReportingRefused, match="line above"):
        canonical(spec(*KEYS, target=BANK, **more), BANK)
    if len(more["above"][0]) == 1:
        canonical(spec(**more), PLAIN)  # a data object's layout stays free


def test_a_file_kinds_heading_holds_no_digit_over_a_key_field() -> None:
    for place, value in enumerate(("9999999999", "5000000.00", "058")):
        keys = [dict(column) for column in KEYS]
        keys[place]["heading"] = value
        with pytest.raises(ReportingRefused, match=f"column {place + 1}, heading"):
            canonical(spec(*keys, target=BANK), BANK)
    stored = canonical(
        spec(
            *KEYS,
            col("Address line 2", field="name"),
            target=BANK,
            above=[["Salaries"]],
        ),
        BANK,
    )
    assert stored["above"] == [["Salaries"]]


def test_a_key_of_only_spaces_is_nothing_to_write() -> None:
    stored = canonical(spec(*KEYS, target=BANK), BANK)
    made = export_layout("t", 1, stored, BANK, [])
    with pytest.raises(TabularRefused, match="nothing to write"):
        made.columns[0].cell({"account": "   "}, 1)


def test_leaving_characters_out_may_not_empty_a_needed_column() -> None:
    with pytest.raises(TabularRefused, match="nothing to write"):
        written(col(field="name", empty="no", without="Ada"))
    warnings: list[str] = []
    assert written(
        col(field="name", empty="warn", without="Ada"), warnings=warnings
    ) in (
        None,
        "",
    )
    assert warnings == ["row 1, column 1: empty"]


def test_fields_of_one_label_are_told_apart() -> None:
    fields = (*FIELDS, SourceColumn("other_account", label="Account", example="1"))
    target = Target("pay.payments", "Payments", fields)
    words = words_for(None, None, None)
    old = canonical(spec(col("A", field="account"), target=target), target)
    new = canonical(spec(col("A", field="other_account"), target=target), target)
    assert differences(old, new, target, words) == [
        "Column 1: Account (account) → Account (other_account)"
    ]


def test_a_hidden_fixed_filter_is_not_told() -> None:
    words = words_for(None, None, None)
    old = canonical(spec(), PLAIN)
    new = {**old, "filters": {"name": "secretword"}}
    assert differences(old, new, PLAIN, words, hidden=frozenset({"name"})) == []
    assert "secretword" in differences(old, new, PLAIN, words)[0]


@pytest.mark.parametrize("field", BANK.exact)
def test_every_exact_field_of_a_file_kind_refuses_a_fixed_value(field) -> None:
    others = [col(field=name) for name in BANK.exact if name != field]
    for column in (
        col(text="9999999999"),
        col(line=True),
        col(field=field, text="9999999999"),
        col(field=field, line=True),
        col(field=(field, "name")),
    ):
        with pytest.raises(ReportingRefused, match="needs its own column"):
            canonical(spec(*others, column, target=BANK), BANK)


def test_a_key_heading_with_words_may_hold_digits_and_is_500_long() -> None:
    keys = [dict(column) for column in KEYS]
    keys[0]["heading"] = "ACCOUNT NUMBER Numeric (10 digits)"
    keys[1]["heading"] = "Amount " + "x" * 493
    stored = canonical(spec(*keys, target=BANK), BANK)
    assert len(stored["columns"][1]["heading"]) == 500
    keys[1]["heading"] += "x"
    with pytest.raises(ReportingRefused, match="column 2, heading"):
        canonical(spec(*keys, target=BANK), BANK)


@pytest.mark.parametrize(
    "text", ["{Payee account}", "{name", "a } b", "{}", "{salary}"]
)
def test_every_unknown_or_open_brace_is_refused_and_the_fields_named(text) -> None:
    with pytest.raises(ReportingRefused, match=r"\{account\}.*\{name\}"):
        canonical(spec(col(text=text)), PLAIN)
    with pytest.raises(ReportingRefused, match="line above 1"):
        canonical(spec(above=[[text]]), PLAIN)


@pytest.mark.parametrize(
    ("text", "kind"), [("a\nb", "csv"), ("a,b", "csv"), ("a\u2028b", "xlsx")]
)
def test_fixed_text_in_a_bank_file_splits_nothing(text, kind) -> None:
    raw = spec(*KEYS, col(text=text), target=BANK, file_type=kind)
    with pytest.raises(ReportingRefused, match="column 4"):
        canonical(raw, BANK)
    canonical(spec(col(text="a,b"), file_type="xlsx"), PLAIN)


def test_the_two_bank_formats_are_on_the_list() -> None:
    keys = [dict(column) for column in KEYS]
    keys[1]["excel_format"] = "two_decimals_red"
    due = col(field="due", excel_format="date_or_text")
    stored = canonical(spec(*keys, due, target=BANK, file_type="xlsx"), BANK)
    made = export_layout("t", 1, stored, BANK, [])
    assert [made.columns[1].number_format, made.columns[3].number_format] == [
        "0.00;[Red]0.00",
        "dd/mm/yyyy;@",
    ]


@pytest.mark.parametrize(
    ("raw", "at"),
    [
        (spec(name=" "), "name"),
        (spec(delimiter="0"), "delimiter"),
        (spec(above=[["{x}"]]), "above"),
        (spec(filters={"area": "x"}), "f.area"),
        (spec(col(field="name", colour="red")), "column:1"),
        (spec(*KEYS[1:], target=BANK), "columns"),
        (spec(col(field="account", capitals=True), *KEYS[1:], target=BANK), "column:1"),
    ],
)
def test_a_refusal_says_where_it_belongs(raw, at) -> None:
    target = BANK if raw["data"] == BANK.code else PLAIN
    with pytest.raises(ReportingRefused) as caught:
        canonical(raw, target)
    assert caught.value.at == at


@pytest.mark.parametrize(
    "token",
    [
        '[1e999,[],"%s"]',
        '[1,[["amount","","sNaN"]],"%s"]',
        '[1,[["amount","","Infinity"]],"%s"]',
        '[true,[],"%s"]',
        '[1.5,[],"%s"]',
        "[" * 100000 + "%s",
    ],
    ids=["huge count", "sNaN", "infinity", "bool", "fraction", "deep"],
)
def test_a_hand_made_token_is_refused(token) -> None:
    with pytest.raises(ReportingRefused, match="show the number of lines again"):
        read_token(token % ("a" * 64))


NAMED = "{organisation} {month} {month_short} {month_year} {period}"


def test_the_fixed_names_may_stand_above_the_table() -> None:
    assert canonical(spec(above=[[NAMED]]), PLAIN)["above"] == [[NAMED]]


def test_data_without_a_period_names_only_the_organisation() -> None:
    undated = Dataset(
        "pay.people", "People", FIELDS[:4], "pay.read", None, key=None, filters=()
    )
    target = Target("pay.people", "People", undated.columns, dataset=undated)
    canonical(spec(above=[["{organisation}"]], target=target), target)
    with pytest.raises(ReportingRefused, match="no period"):
        canonical(spec(above=[["{month}"]], target=target), target)


@pytest.mark.parametrize("name", ["{month_year}", "{organisation}"])
def test_no_name_stands_over_a_key_field(name) -> None:
    raw = spec(*KEYS, col(field="name"), target=BANK, above=[[name]])
    with pytest.raises(ReportingRefused, match="key field"):
        canonical(raw, BANK)
    canonical(
        spec(*KEYS, col(field="name"), target=BANK, above=[["", "", "", name]]), BANK
    )


def test_month_and_year_are_written_as_six_digits() -> None:
    assert written(col(field="due", date="month-year")) == "012026"
