"""Cancelled lines are let go before sold lines are taken, and both before new
prices are applied; none of it is money.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import jobs


def test_the_order_of_what_comes_before_charging(monkeypatch) -> None:
    done: list[str] = []
    line, contract = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(
        jobs,
        "cancelled_lines",
        stand_in(jobs.cancelled_lines, lambda *a: [(line, contract, "on")]),
    )
    monkeypatch.setattr(
        jobs,
        "forget_line",
        stand_in(jobs.forget_line, lambda *a: done.append("let go")),
    )
    monkeypatch.setattr(
        jobs, "lines_left", stand_in(jobs.lines_left, lambda *a: ["sold"])
    )
    monkeypatch.setattr(
        jobs, "take", stand_in(jobs.take, lambda *a: done.append("taken"))
    )
    monkeypatch.setattr(
        jobs,
        "contracts_waiting",
        stand_in(jobs.contracts_waiting, lambda *a: [contract]),
    )
    monkeypatch.setattr(
        jobs,
        "apply_contract",
        stand_in(jobs.apply_contract, lambda *a: done.append("priced")),
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    counted = {"failed": 0}

    jobs.terms_first(sessions, uuid.uuid4(), "job", datetime.now(UTC), counted, set())

    assert (done, counted) == (["let go", "taken", "priced"], {"failed": 0})
