"""Groups, "not", and the value before a change."""

from __future__ import annotations

from dotmac_workflow_runtime.automation_conditions import met, rows_of_tree, tree_of

ROW = {"stage": "done", "size": 5}


def test_any_of_a_group() -> None:
    group = {
        "any": [
            {"field": "stage", "op": "is", "value": "open"},
            {"field": "size", "op": "greater", "value": "4"},
        ]
    }
    assert met(ROW, [group])


def test_not_of_a_field_that_cannot_be_read_is_not_met() -> None:
    assert not met(ROW, [{"not": {"field": "gone", "op": "is", "value": "x"}}])


def test_the_value_before_the_change() -> None:
    was_open = [{"field": "stage", "op": "is", "value": "open", "was": "1"}]
    assert met(ROW, was_open, {"stage": "open"})
    assert not met(ROW, was_open)


def test_the_page_rows_come_back_from_the_stored_tree() -> None:
    rows = [
        {"field": "stage", "op": "is", "value": "done", "negate": "1", "group": ""},
        {"field": "size", "op": "less", "value": "9", "group": "1"},
        {"field": "size", "op": "greater", "value": "1", "group": "1"},
    ]
    match, back = rows_of_tree(tree_of("any", rows))
    assert match == "any"
    assert [(r["field"], r["negate"], r["group"]) for r in back] == [
        ("stage", "1", ""),
        ("size", "", "1"),
        ("size", "", "1"),
    ]
