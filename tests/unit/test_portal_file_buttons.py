"""The portal's buttons under a person's own file: shown to others while the
record takes files, taken away only while it is at its start. Written new, not
run.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_portal import web


def test_a_file_that_stays_may_still_be_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_id = uuid.uuid4()
    road = SimpleNamespace(
        removable=lambda *_: frozenset({file_id}),
        marks=lambda *_: {file_id: frozenset()},
        named=lambda *_: [(file_id, "photo.png")],
    )
    monkeypatch.setattr(web, "record_files_road", lambda: road)
    monkeypatch.setattr(web, "_files_on", lambda _asker: True)
    monkeypatch.setattr(web, "_said", lambda *_: SimpleNamespace(attaches=True))
    monkeypatch.setattr(web, "own_files_open", lambda *a, **k: None)
    monkeypatch.setattr(web, "own_files_removable", lambda *_: False)
    monkeypatch.setattr(web, "own_mark_audiences", lambda *_: ("customer",))
    asker: Any = SimpleNamespace(
        ctx=None,
        audience="installer",
        words={"show_to_customer": "Show to the customer"},
        url=lambda name, **_: "/" + name,
    )
    item: Any = SimpleNamespace(code="work_orders.visit")
    [found], _ = web._files(asker, item, uuid.uuid4())
    assert not found["remove"]
    assert [each["label"] for each in found["marks"]] == ["Show to the customer"]
