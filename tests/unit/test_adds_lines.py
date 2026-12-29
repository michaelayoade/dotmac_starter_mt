"""An action that makes a set of new lines, all or none."""

import inspect

import pytest
from dotmac_kernel import doctype, doctype_resource, record_actions


def test_new_lines_are_named_like_line_values() -> None:
    said = doctype.action(
        "add",
        "Add",
        right="x.y.change",
        from_states=("open",),
        adds_lines=("lines.days",),
    )
    assert said.added_fields == ("days",)


@pytest.mark.parametrize(
    "wrong", [{"adds_lines": ("days",)}, {"adds_lines": ("lines.days",), "bulk": True}]
)
def test_what_can_not_be_declared(wrong: dict[str, object]) -> None:
    with pytest.raises(doctype.KindError):
        doctype.action("add", "Add", right="x.y.change", from_states=("open",), **wrong)


def test_lines_and_action_stand_or_fall_together_and_go_by_the_lines_new() -> None:
    road = inspect.getsource(record_actions.carry_out)
    assert "conflict_savepoint(ctx.db) if action.adds_lines" in road
    assert 'send(ctx, line, "create"' in inspect.getsource(doctype_resource.add_lines)
