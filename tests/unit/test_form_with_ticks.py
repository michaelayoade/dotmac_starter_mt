"""D-1758: a form with tick boxes still says what its boxes opened with, so a
colleague's change shows and a message stands once. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.lists import FIELD_ERROR_WORDS
from dotmac_staff_workspace import list_ops


def test_the_text_box_of_a_form_with_tick_boxes_keeps_its_opening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn: dict[str, Any] = {}

    def render(
        request: Any, template: str, context: dict[str, Any], status: int
    ) -> Any:
        drawn.update(context)
        return SimpleNamespace(headers={})

    stand_ins: dict[str, Any] = {
        "_field_views": lambda *a, **k: [{"name": "note"}, {"name": "chosen"}],
        "open_parts": lambda *a: None,
        "_line_boxes_of": lambda *a: None,
        "_adds_of": lambda *a: None,
        "_runs_of": lambda *a: (),
        "_many_of": lambda *a: {"chosen": object()},
        "_tick_view": lambda *a: {"code": "chosen", "rows": [1]},
        "_record_name": lambda *a: "",
        "_words": lambda *a: {},
        "render_page": render,
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(list_ops, name, stand_in)
    action = SimpleNamespace(
        label="Press",
        confirm="",
        held=None,
        how=None,
        line_rows=None,
        confirm_self=False,
        works_out=None,
        tone="",
        submit="",
        code="press",
    )
    opened = SimpleNamespace(
        label=str, spec=SimpleNamespace(title="Things"), page_path="/things", ctx=None
    )
    request = SimpleNamespace(
        url=SimpleNamespace(path="/things/1/press"), headers={}, query_params={}
    )
    list_ops._draw_form(
        request,  # type: ignore[arg-type]
        opened,  # type: ignore[arg-type]
        action,
        values={"note": "as saved", "chosen": "[]"},
        errors={
            "note": FIELD_ERROR_WORDS["required"],
            "chosen": FIELD_ERROR_WORDS["required"],
        },
        key="k",
        version="1",
        record={"id": "1"},
    )
    assert drawn["was"] == {"note": "as saved"}
    # the text box carries its own message; the tick question's is said once
    assert drawn["problems"] == [FIELD_ERROR_WORDS["required"].default]
