"""A declared step's written fields ask the record's check. Written new, not run."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest
from dotmac_assets.models import Vehicle
from dotmac_kernel import record_actions
from dotmac_kernel.lists import SaidRefusal


def _ask(action: Any, monkeypatch: pytest.MonkeyPatch, plate: str) -> None:
    def refuse(_ctx: Any, _record: Any, values: Any) -> None:
        raise SaidRefusal(f"taken: {values['plate']}")

    monkeypatch.setitem(record_actions._CHECKS, Vehicle, refuse)
    record_actions._ask_record_check(
        None, Vehicle, action, uuid.uuid4(), {"plate": plate}
    )


def _step() -> Any:
    life = Vehicle.__kind__.lifecycle
    return next(a for a in life.actions if a.code == "change_registration")


def test_a_written_field_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SaidRefusal):
        _ask(_step(), monkeypatch, "AB1")


def test_nothing_written_and_a_step_that_takes_back_ask_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ask(_step(), monkeypatch, "")
    _ask(replace(_step(), even_off=True), monkeypatch, "AB1")
    _ask(replace(_step(), reverses=True), monkeypatch, "AB1")
