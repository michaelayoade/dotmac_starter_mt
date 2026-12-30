"""An error on a new line is shown, not raised (D-1802)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace import list_ops


def test_an_error_on_a_new_line_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(list_ops, "_line_ctx", lambda opened, line: None)
    opened: Any = SimpleNamespace(label=lambda text: getattr(text, "default", text))
    spec = SimpleNamespace(title="Lines")
    line = SimpleNamespace(kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)))
    boxes = {"name": SimpleNamespace(label="Name", value_type="text", kind="text")}
    needed = SimpleNamespace(word=LocalizedText("made_up.needed", "Needed"), params={})
    view = list_ops._new_line_view(
        opened, line, boxes, "", {"new_lines.0.name": needed}, {}
    )
    assert view["rows"][0]["fields"][0]["error"] == "Needed"
