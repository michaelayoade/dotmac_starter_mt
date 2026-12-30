"""Sales holds a sold line whose money was taken back. Written, not run."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import actions, sold
from dotmac_subscriptions.statuses import NotCharged

TENANT, LINE = uuid.uuid4(), uuid.uuid4()


def _service(status: str = "waiting"):
    return SimpleNamespace(status=status, held_for_payment=False, not_charged=None)


@pytest.mark.parametrize(
    ("status", "begun", "held"),
    [("waiting", False, True), ("waiting", True, False), ("active", False, False)],
)
def test_only_what_has_not_begun_is_held(monkeypatch, status, begun, held) -> None:
    service = _service(status)
    monkeypatch.setattr(sold.LINE_WORK, "started", lambda *a: begun)
    sold._hold_service(SimpleNamespace(scalar=lambda _q: service), TENANT, LINE)
    assert service.held_for_payment is held


def test_both_may_be_told_twice_and_a_held_one_is_not_started(monkeypatch) -> None:
    service, row = _service(), SimpleNamespace(unpaid=False)
    monkeypatch.setattr(sold, "_held", stand_in(sold._held, lambda *a: row))
    monkeypatch.setattr(sold, "_contract", stand_in(sold._contract, lambda *a: service))
    monkeypatch.setattr(sold.LINE_WORK, "started", lambda *a: False)
    db = SimpleNamespace(scalar=lambda _q: service, flush=lambda: None)
    for _ in range(2):
        sold.LINE_WORK.hold(db, TENANT, LINE)
    assert row.unpaid and actions._not_approved(None, service)
    assert service.not_charged == NotCharged.waits_for_payment
    for _ in range(2):
        sold.LINE_WORK.release(db, TENANT, LINE)
    assert not row.unpaid and not service.held_for_payment
