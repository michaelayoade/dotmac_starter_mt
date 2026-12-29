"""What moves money or stock, posts, or is a document stays closed to files
until its owner says why it may come by one."""

from __future__ import annotations

import importlib
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from dotmac_imports.contracts import FieldSpec
from dotmac_imports.definitions import _readable_specs, closed_to_files
from dotmac_people.staff_forms import joining_list_due


def _resource(
    actions: tuple[str, ...], lines: tuple = (), why: str = "", never: str = ""
):
    spec = SimpleNamespace(actions=[SimpleNamespace(code=c) for c in actions])
    said = SimpleNamespace(
        from_file=why, never_from_file=never, import_right="zz.import"
    )
    return SimpleNamespace(
        model=SimpleNamespace(__kind__=said),
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        lines=lines,
    )


_LINE = _resource(("create",))


@pytest.mark.parametrize("step", ["book", "post", "pay", "reverse"])
def test_a_step_that_moves_money_closes_it(step: str) -> None:
    assert "moves money" in closed_to_files(_resource(("create", step)))


def test_a_document_with_lines_is_closed_until_opened() -> None:
    assert closed_to_files(_resource(("create",), (_LINE,)))
    opened = _resource(("create", "post"), (_LINE,), why="A draft.")
    assert closed_to_files(opened) == ""


def test_a_request_with_an_approval_alone_stays_open() -> None:
    assert closed_to_files(_resource(("create", "approve", "refuse"))) == ""


def test_a_record_that_says_never_is_closed_with_its_reason() -> None:
    closed = _resource(("create",), never="A decision is never made by a file.")
    assert closed_to_files(closed) == "A decision is never made by a file."


def test_an_amount_without_its_currency_column_is_a_plain_figure() -> None:
    field = FieldSpec(
        "line__price",
        label="Line: Price",
        value_type="money",
        currency_field="line__currency",
    )
    (said,) = _readable_specs([field], True)
    assert said.currency_field is None and said.decimals == 6


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("dotmac_customers.models", "PortalRole"),
        ("dotmac_network_control.definitions", "DeviceRollout"),
        ("dotmac_network_access.definitions", "AccessLogin"),
        (
            "dotmac_reseller_management.definitions",
            "ResellerCustomerAccountBinding",
        ),
        ("dotmac_inbox.screens.definitions", "LaterReply"),
    ],
)
def test_a_record_whose_making_gives_access_or_sends_says_no(
    module: str, name: str
) -> None:
    """By its own declaration, so that no rule about steps has to guess."""
    model = getattr(importlib.import_module(module), name)
    assert closed_to_files(SimpleNamespace(model=model, lines=()))
    assert model.__kind__.never_from_file


@pytest.mark.parametrize(
    ("key", "days", "due"),
    [
        ("import:run:1:1", -1, False),
        ("import:run:1:1", 0, True),
        ("import:run:1:1", 30, True),
        ("form-key", -400, True),
    ],
)
def test_the_joining_list_of_an_imported_person(key: str, days: int, due: bool) -> None:
    today = date(2026, 6, 1)
    assert joining_list_due(key, today + timedelta(days=days), today) is due


def test_a_supplier_bill_and_a_person_say_what_makes_them_the_same() -> None:
    bills = importlib.import_module("dotmac_payables.records").SupplierBill
    staff = importlib.import_module("dotmac_people.records")
    importlib.import_module("dotmac_people.manifest")
    assert bills.__kind__.same_record == ("supplier", "supplier_number")
    assert staff.Employee.__kind__.same_record == ("staff_number:employee_code",)
