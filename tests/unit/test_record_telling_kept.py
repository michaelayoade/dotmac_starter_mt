"""A listener that fails doesn't stop the save, and what it missed is kept."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import Partner
from dotmac_workflow_runtime import automation_events


class _Connection:
    def __init__(self) -> None:
        self.written: list[dict[str, Any]] = []

    def begin_nested(self) -> Any:
        return nullcontext()

    def execute(self, statement: Any) -> None:
        self.written.append(statement.compile().params)


class _Fails:
    def happened(self, connection: object, events: object) -> None:
        raise RuntimeError("away")


def test_what_was_not_passed_on_is_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    listener = Partner("integration", _Fails())
    monkeypatch.setattr(
        automation_events, "active_contributions", lambda point: (listener,)
    )
    connection, tenant_id, record_id = _Connection(), uuid4(), uuid4()
    happened = [
        (SimpleNamespace(code="party.party"), tenant_id, record_id, {"made"}, None)
    ]
    automation_events._tell(connection, happened)
    (kept,) = connection.written
    assert kept["event_type"] == automation_events.MISSED
    assert kept["payload"] == {
        "listener": "integration",
        "events": [["party.party", str(record_id), ["made"]]],
    }
