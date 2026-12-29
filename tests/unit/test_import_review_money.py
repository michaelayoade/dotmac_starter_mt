"""Money conditions of the review of 26 December 2026: what a file may set, how
amounts are read and which right a field asks."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from dotmac_imports.contracts import (
    ChoiceRefused,
    FieldDeclarationError,
    FieldSet,
    FieldSpec,
)
from dotmac_imports.kinds import FileChoice
from dotmac_imports.service import read_choices
from dotmac_imports.values import Formats, ValueRefused, parse_value, read_row
from dotmac_kernel.datasets import LOAD, SourceColumn
from dotmac_kernel.field_values import read_value

from tests.imports_kit import make_kind


def choice(name: str = "outcome", *values: str, **more: Any) -> FieldSpec:
    words = tuple((v, w) for v, w in (("open", "Open"), ("done", "Done")))
    return FieldSpec(
        name,
        label="Outcome",
        value_type="choice",
        choices=values or ("open", "done"),
        choice_words=words,
        **more,
    )


@pytest.mark.parametrize("value", ["posted", "Paid", "approved", "cleared"])
def test_a_choice_that_says_a_forbidden_state_is_not_declared(value: str) -> None:
    with pytest.raises(FieldDeclarationError, match="a file may never set"):
        make_kind(fields=FieldSet((choice("outcome", "open", value.lower()),)))


@pytest.mark.parametrize("name", ["is_paid", "posted", "has_approved"])
def test_a_yes_no_that_is_a_state_is_not_declared(name: str) -> None:
    spec = FieldSpec(name, label="Flag", value_type="boolean")
    with pytest.raises(FieldDeclarationError, match="a file may never set"):
        make_kind(fields=FieldSet((spec,)))


def test_a_field_named_as_a_state_is_not_a_yes_no() -> None:
    spec = FieldSpec("settled", label="Settled", value_type="boolean", state=True)
    with pytest.raises(FieldDeclarationError, match="a file may never set"):
        make_kind(fields=FieldSet((spec,)))


@pytest.mark.parametrize(
    "spec",
    [
        FieldSpec("status", starts=("draft",)),
        FieldSpec("state", starts=("draft",)),
        FieldSpec("billing_state", starts=("draft",)),
        FieldSpec("stage", state=True, starts=("draft",)),
    ],
)
def test_the_word_is_refused_in_a_state_field(spec: FieldSpec) -> None:
    for text in ("Posted", " PAID ", "approved"):
        with pytest.raises(ValueRefused) as caught:
            parse_value(spec, text, Formats())
        assert caught.value.code == "status_not_from_a_file"
    assert parse_value(spec, "draft", Formats()) == "draft"


def test_the_value_after_reading_decides() -> None:
    spec = FieldSpec(
        "outcome",
        value_type="choice",
        choices=("open", "posted"),
        choice_words=(("posted", "Booked"),),
    )
    with pytest.raises(ValueRefused) as caught:
        parse_value(spec, "Booked", Formats())
    assert caught.value.code == "status_not_from_a_file"


def test_a_free_text_that_is_no_state_keeps_its_words() -> None:
    assert parse_value(FieldSpec("note"), "paid", Formats()) == "paid"


@pytest.mark.parametrize(
    ("sign", "text"),
    [
        ("point", "0,500"),
        ("comma", "0.500"),
        ("point", "00,500"),
        ("point", "-0,500"),
        ("point", "012,500"),
    ],
)
def test_a_grouped_number_never_begins_with_zero(sign: str, text: str) -> None:
    for decimals in (None, 2):
        with pytest.raises(ValueRefused):
            read_value("decimal", text, Formats(decimal_sign=sign), decimals=decimals)
    assert read_value("decimal", "1,500", Formats()) == "1500"
    assert read_value("decimal", "0.5", Formats()) == "0.5"


def money(**more: Any) -> FieldSpec:
    if "currency_field" not in more:
        more.setdefault("currency", "NGN")
    source = SourceColumn("amount", type="money", uses=LOAD)
    return FieldSpec.of(source, **more)


def test_money_takes_the_currencys_decimals() -> None:
    for text in ("1.234", "2.500"):
        with pytest.raises(ValueRefused) as caught:
            parse_value(money(), text, Formats())
        assert caught.value.code == "too_many_decimals"
    assert parse_value(money(), "1.23", Formats()) == "1.23"
    assert parse_value(money(currency="JPY"), "12", Formats()) == "12"
    with pytest.raises(ValueRefused):
        parse_value(money(currency="JPY"), "12.5", Formats())


@pytest.mark.parametrize(
    ("code", "text", "taken"),
    [
        ("NGN", "1.25", True),
        ("NGN", "1.234", False),
        ("JPY", "1.5", False),
        ("JPY", "12", True),
        ("KWD", "1.234", True),
    ],
)
def test_the_row_currency_says_the_decimals(code: str, text: str, taken: bool) -> None:
    fields = FieldSet((money(currency_field="currency"), FieldSpec("currency")))
    _, issues = read_row(
        fields, {"amount": text, "currency": code}, Formats(), number=1
    )
    assert [i.code for i in issues] == ([] if taken else ["too_many_decimals"])


def test_the_change_right_of_a_field_is_kept() -> None:
    source = SourceColumn("price", uses=LOAD, change_permission="widgets.price")
    assert FieldSpec.of(source).write_permission == "widgets.price"
    with pytest.raises(FieldDeclarationError, match="owns"):
        FieldSpec.of(source, write_permission="widgets.other")


def test_a_field_of_data_without_marks_is_refused() -> None:
    with pytest.raises(FieldDeclarationError, match="LOAD"):
        FieldSpec.of(SourceColumn("price"))


def test_a_choice_for_the_whole_file_may_not_say_one_either() -> None:
    picked = FileChoice(
        "outcome",
        "Outcome",
        value_type="choice",
        options=lambda db, tenant: [("posted", "Booked")],
    )
    kind = make_kind(choices=(picked,))
    with pytest.raises(ChoiceRefused):
        read_choices(None, uuid.uuid4(), kind, {"outcome": "posted"}, Formats())  # type: ignore[arg-type]


@pytest.mark.parametrize("code", ["Naira", "XXX", "XAU", "", "N"])
def test_a_currency_the_system_does_not_know_refuses_its_row(code: str) -> None:
    fields = FieldSet((money(currency_field="currency"), FieldSpec("currency")))
    _, issues = read_row(
        fields, {"amount": "5.55", "currency": code}, Formats(), number=1
    )
    assert [i.code for i in issues] == ["unknown_currency"]


def test_an_empty_currency_cell_takes_the_kinds_currency() -> None:
    spec = money(currency_field="currency", currency="JPY")
    fields = FieldSet((spec, FieldSpec("currency")))
    for text, codes in (("5", []), ("5.5", ["too_many_decimals"])):
        _, issues = read_row(
            fields, {"amount": text, "currency": ""}, Formats(), number=1
        )
        assert [i.code for i in issues] == codes


def test_money_names_its_currency() -> None:
    source = SourceColumn("amount", type="money", uses=LOAD)
    for named in ({}, {"currency": "XAU"}, {"currency": "Naira"}):
        with pytest.raises(FieldDeclarationError, match="currency"):
            FieldSpec.of(source, **named)


def test_a_currency_field_that_does_not_exist_is_refused() -> None:
    fields = FieldSet((money(currency_field="nope"),))
    with pytest.raises(FieldDeclarationError, match="no currency field"):
        make_kind(fields=fields)
