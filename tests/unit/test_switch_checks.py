"""The general switches ask what a change of the form asks. Written new, not run."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.doctype_resource import _switches
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.web_surfaces import LocalizedText


def _off(ask: Any, row: Any) -> Any:
    _, off = _switches(
        "zz.thing",
        "zz.thing.change",
        "active",
        lambda _ctx, _id: row,
        LocalizedText("zz.gone", "Gone"),
        ask,
    )
    return off


def test_a_refusal_leaves_the_record_as_it_was() -> None:
    row = SimpleNamespace(active=True)
    asked: list[Mapping[str, Any]] = []

    def ask(_ctx: Any, _row: Any, on: bool) -> None:
        asked.append({"active": on})
        raise SaidRefusal("Customers hold this position.")

    with pytest.raises(SaidRefusal):
        _off(ask, row).run(SimpleNamespace(), uuid.uuid4(), {})
    assert row.active is True
    assert asked == [{"active": False}]


def test_a_switch_with_nothing_against_it_is_set() -> None:
    row = SimpleNamespace(active=True)
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None))
    _off(lambda *_: None, row).run(ctx, uuid.uuid4(), {})
    assert row.active is False
