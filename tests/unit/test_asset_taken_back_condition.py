"""An asset taken back keeps the condition it came back in (D-1450)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions
from dotmac_assets.contracts import AssetCondition, AssignmentStatus

NOW = datetime(2030, 1, 7, tzinfo=UTC)


@pytest.mark.parametrize(
    ("said", "kept"), [("damaged", AssetCondition.DAMAGED), (None, None)]
)
def test_what_was_said_goes_to_the_assignment(monkeypatch, said, kept) -> None:
    ended = []
    monkeypatch.setattr(actions, "_session", lambda asset: None)
    monkeypatch.setattr(
        actions, "_active_assignment", lambda *a: SimpleNamespace(id=uuid4())
    )
    monkeypatch.setattr(actions, "_on", lambda *a: NOW.date())
    monkeypatch.setattr(actions, "_who", lambda locked: None)
    monkeypatch.setattr(
        actions, "end_assignment", lambda db, **kwargs: ended.append(kwargs["request"])
    )
    value = SimpleNamespace(
        values={} if said is None else {"returned_as": said}, reason=""
    )
    asset = SimpleNamespace(tenant_id=uuid4(), id=uuid4())
    actions._end_custody(None, asset, value, NOW, AssignmentStatus.RETURNED)
    assert ended[0].condition_on_return == kept
