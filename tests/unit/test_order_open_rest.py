"""An order from a file brings only its open rest (E81). Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_imports import definitions
from dotmac_imports.contracts import RowRejected
from dotmac_kernel.doctype_resource import FileRefusal, FileTaken
from dotmac_procurement import old_orders
from dotmac_procurement.models import PurchaseOrder

_CTX = SimpleNamespace(db=None, tenant_id=uuid4())


@pytest.fixture(autouse=True)
def partly(monkeypatch) -> SimpleNamespace:
    held = SimpleNamespace(allowed=True)
    monkeypatch.setattr(old_orders, "resolve", lambda *a, **k: held.allowed)
    return held


def _line(ordered="10", received="0", billed="0", **more: str) -> tuple:
    given = {
        "description": "Cable",
        "quantity_ordered": ordered,
        "received_before": received,
        "billed_before": billed,
        **more,
    }
    return ("purchase_order_line", {k: v for k, v in given.items() if v})


def _rest(*lines):
    return old_orders.open_rest(_CTX, {"old_number": "123"}, lines)


def test_the_line_orders_the_rest_and_the_figures_stand_in_words() -> None:
    made = _rest(_line("10", "6", "6"))
    assert isinstance(made, FileTaken)
    assert made.lines == [{"description": "Cable", "quantity_ordered": "4"}]
    words = made.written["old_order_figures"]
    assert "old order 123" in words
    assert "10 ordered, 6 received and billed before, 4 on this order" in words


def test_a_finished_line_is_not_made_but_is_still_said() -> None:
    made = _rest(_line("2", "2", "2"), _line("5"))
    assert isinstance(made, FileTaken)
    assert made.lines[0] is None and made.lines[1]["quantity_ordered"] == "5"
    assert "2 ordered, 2 received" in made.written["old_order_figures"]


@pytest.mark.parametrize(
    ("line", "code"),
    [
        (_line("10", "6", "4"), "received_billed_differ"),
        (_line("10", "6", ""), "before_not_said"),
        (_line("10", "", "3"), "before_not_said"),
        (_line("10", "", ""), "before_not_said"),
        (_line("10", "11", "11"), "over_received"),
        (_line("10", "-1", "-1"), "quantities"),
        (_line("0"), "quantities"),
        (_line("10", "6", "6", tax_amount="7.50"), "tax_of_the_rest"),
        (_line("10", "10", "10"), "nothing_left"),
    ],
)
def test_what_an_order_may_not_bring(line, code) -> None:
    said = _rest(line)
    assert isinstance(said, FileRefusal) and said.code == code


def test_a_line_wholly_to_come_keeps_its_tax() -> None:
    made = _rest(_line("10", tax_amount="7.50"))
    assert made.lines[0]["tax_amount"] == "7.50"


def test_an_empty_figure_is_refused_with_the_setting_off_too(partly) -> None:
    partly.allowed = False
    assert _rest(_line("10", "", "")).code == "before_not_said"


def test_the_order_says_what_the_file_does_not_bring() -> None:
    words = _rest(_line("10", "6", "6"), _line("5")).written["old_order_figures"]
    assert "contract with what is left of its value" in words
    assert "old advance to the supplier separately" in words
    partly_line, whole_line = words.split("\n")[2:]
    assert "No tax is given for this rest: enter it on the draft." in partly_line
    assert "No tax" not in whole_line


def test_an_order_without_a_line(partly) -> None:
    assert _rest().code == "no_line"


def test_the_setting_shuts_what_was_received_before(partly) -> None:
    partly.allowed = False
    assert _rest(_line("10", "1", "1")).code == "received_before_off"
    assert isinstance(_rest(_line("10")), FileTaken)


def test_the_import_refuses_an_answer_with_other_lines() -> None:
    part = SimpleNamespace(
        prefix="purchase_order_line__",
        resource=SimpleNamespace(
            model=SimpleNamespace(__kind__=SimpleNamespace(code="line"))
        ),
    )
    owner = SimpleNamespace(whole_file=lambda *a: FileTaken({}, []))
    with pytest.raises(RowRejected):
        definitions._whole(_CTX, owner, {}, [(part, [{}], [4])], 4)


@pytest.mark.parametrize(
    "name", ["old_order_figure", "status", "total_amount", "order_number"]
)
def test_what_a_file_writes_is_a_text_no_form_asks(name) -> None:
    definitions._check_written(PurchaseOrder, {"old_order_figures": "words"})
    with pytest.raises(ValueError, match="may not write"):
        definitions._check_written(PurchaseOrder, {name: "x"})
