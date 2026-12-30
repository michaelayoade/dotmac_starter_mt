"""What staff write on a record is read back on its page."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.record_comments import Comment
from dotmac_staff_workspace import record_routes


def test_the_panel_reads_what_was_written(monkeypatch: pytest.MonkeyPatch) -> None:
    written: dict[str, list[Comment]] = {
        "sales.order": [
            Comment(
                uuid.uuid4(),
                uuid.uuid4(),
                "Call back",
                ("reseller",),
                SimpleNamespace(),  # type: ignore[arg-type]
                False,
                True,
            )
        ]
    }
    road = SimpleNamespace(
        on=lambda ctx, kind: kind == "sales.order",
        listed=lambda ctx, kind, record_id, audience: written.get(kind, []),
    )
    kind = SimpleNamespace(
        code="order",
        change="sales.order.change",
        shown=(SimpleNamespace(audience="reseller"),),
    )
    item = SimpleNamespace(code="sales.order", model=SimpleNamespace(__kind__=kind))
    monkeypatch.setattr(record_routes, "record_comments_road", lambda: road)
    # the made-up kind is in no register; a real one is asked there
    monkeypatch.setattr(record_routes, "never_outward", lambda code: False)
    monkeypatch.setattr(record_routes, "resource_of", lambda code: item)
    monkeypatch.setattr(record_routes, "_party_names", lambda built, ids: {})
    monkeypatch.setattr(record_routes, "_display", lambda request: None)
    monkeypatch.setattr(record_routes.list_view, "_date_text", lambda when, d: "day")
    built = SimpleNamespace(
        spec=SimpleNamespace(list_code="sales.order"),
        ctx=None,
        opened=SimpleNamespace(holds=lambda code: True),
    )
    request = SimpleNamespace(url=SimpleNamespace(path="/admin/sales/orders/1"))

    panel = record_routes._comments(request, built, str(uuid.uuid4()))

    assert panel is not None
    assert [e["text"] for e in panel["entries"]] == ["Call back"]
    assert panel["audiences"] == ["reseller"]
    assert panel["entries"][0]["shown_to"] == ("reseller",)
    assert panel["entries"][0]["hide"]
