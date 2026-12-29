"""Cancelling an order: nothing running is ended without being asked."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_sales import handover
from dotmac_sales.definitions import CANCEL_WARNS


def test_what_runs_is_said_in_its_makers_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    maker = SimpleNamespace(running=lambda db, tenant, line: "SVC-1 is running")
    silent = SimpleNamespace()
    monkeypatch.setattr(
        handover,
        "active_contributions",
        lambda point: [SimpleNamespace(target=maker), SimpleNamespace(target=silent)],
    )
    assert handover.running(None, uuid4(), uuid4()) == "SVC-1 is running"


def test_the_question_before_says_what_keeps_running() -> None:
    assert "keeps running" in CANCEL_WARNS


def test_cancelling_asks_each_line_for_a_day_and_none_is_chosen() -> None:
    from dotmac_sales.models import SalesOrder

    (step,) = (a for a in SalesOrder.__kind__.lifecycle.actions if a.code == "cancel")
    assert step.line_sets == ("end_service_on",)


def test_nobody_able_to_end_it_is_said_not_assumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "active_contributions", lambda point: [])
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    assert handover.end_on(ctx, uuid4(), None, "why") is False
