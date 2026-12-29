"""State fields: the data object names them and the values a new record may
start with; names are only the second layer."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from dotmac_imports.contracts import FieldDeclarationError, FieldSet, FieldSpec
from dotmac_imports.kinds import FileChoice
from dotmac_imports.values import Formats, ValueRefused, parse_value
from dotmac_kernel.datasets import LOAD, ColumnType, SourceColumn
from dotmac_kernel.web_surfaces import LocalizedText

from tests.imports_kit import make_kind


def words(*codes: str) -> tuple[tuple[str, LocalizedText], ...]:
    return tuple((c, LocalizedText(f"w.{c}", c.title())) for c in codes)


def kind_of(spec: FieldSpec, **more: Any) -> Any:
    return make_kind(fields=FieldSet((spec,)), **more)


def money_kind(spec: FieldSpec) -> Any:
    return kind_of(spec, money=True, good_rows_permitted=False)


def stage(**more: Any) -> SourceColumn:
    return SourceColumn(
        "stage",
        ColumnType.CHOICE,
        "Stage",
        choices=words("draft", "succeeded"),
        uses=LOAD,
        **more,
    )


def test_the_data_object_says_the_state_and_its_start_values() -> None:
    spec = FieldSpec.of(stage(state=True, starts=("draft",)))
    assert (spec.state, spec.starts) == (True, ("draft",))
    kind_of(replace(spec, column_key=None))  # no list to point at
    assert parse_value(spec, "Draft", Formats()) == "draft"
    with pytest.raises(ValueRefused) as caught:
        parse_value(spec, "Succeeded", Formats())
    assert caught.value.code == "status_not_from_a_file"
    for wrong in ({"state": False}, {"starts": ("succeeded",)}):
        with pytest.raises(FieldDeclarationError, match="owns"):
            FieldSpec.of(stage(state=True, starts=("draft",)), **wrong)


@pytest.mark.parametrize(
    "more",
    [
        {"starts": ("draft",)},
        {"state": False, "starts": ("draft",)},
        {"state": True, "starts": ("other",)},
    ],
)
def test_start_values_belong_to_a_state_field(more: dict) -> None:
    with pytest.raises(ValueError, match="start"):
        stage(**more)


@pytest.mark.parametrize(
    "spec",
    [
        FieldSpec("status", label="Status"),
        FieldSpec("billing_state", label="State"),
        FieldSpec("stage", label="Stage", state=True),
        FieldSpec("is_settled", label="Settled", value_type="boolean"),
        FieldSpec("is_reconciled", label="Reconciled", value_type="boolean"),
        FieldSpec("paid_at", label="Paid at", value_type="date"),
    ],
)
def test_a_state_field_without_start_values_is_refused(spec: FieldSpec) -> None:
    with pytest.raises(FieldDeclarationError, match="start values"):
        kind_of(spec)


@pytest.mark.parametrize(
    "value", ["paid", "posted", "succeeded", "settled", "partially_paid"]
)
def test_a_record_never_starts_as_money_moved(value: str) -> None:
    spec = FieldSpec("status", label="Status", starts=(value,))
    with pytest.raises(FieldDeclarationError, match="never set"):
        kind_of(spec)


def test_a_yes_no_about_money_only_starts_as_no() -> None:
    yes = FieldSpec("is_paid", label="Paid", value_type="boolean", starts=("true",))
    with pytest.raises(FieldDeclarationError, match="never set"):
        kind_of(yes)
    no = FieldSpec("is_paid", label="Paid", value_type="boolean", starts=("false",))
    kind_of(no)
    with pytest.raises(ValueRefused):
        parse_value(no, "yes", Formats())


def test_a_field_said_to_be_no_state_keeps_its_values() -> None:
    leave = FieldSpec(
        "leave_type",
        label="Leave",
        value_type="choice",
        choices=("paid", "unpaid"),
        state=False,
    )
    kind_of(leave)
    money_kind(leave)
    assert parse_value(leave, "paid", Formats()) == "paid"
    married = FieldSpec("marital_status", label="Marital status", state=False)
    kind_of(married)


@pytest.mark.parametrize("value_type", ["choice", "boolean"])
def test_a_money_kind_says_what_each_choice_is(value_type: str) -> None:
    choices = ("a", "b") if value_type == "choice" else ()
    spec = FieldSpec("way", label="Way", value_type=value_type, choices=choices)
    kind_of(spec)
    with pytest.raises(FieldDeclarationError, match="whether it is"):
        money_kind(spec)


def test_an_amount_of_a_money_kind_says_its_decimals() -> None:
    with pytest.raises(FieldDeclarationError, match="decimals"):
        money_kind(FieldSpec("amount", label="Amount", value_type="decimal"))
    money_kind(FieldSpec("amount", label="Amount", value_type="decimal", decimals=2))
    kind_of(FieldSpec("weight", label="Weight", value_type="decimal"))


def test_a_choice_for_the_whole_file_is_never_a_state() -> None:
    picked = FileChoice("status", "Status", value_type="text")
    with pytest.raises(FieldDeclarationError, match="state"):
        make_kind(choices=(picked,))
