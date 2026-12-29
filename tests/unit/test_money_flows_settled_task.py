"""Settled money reaches a waiting charge at once: the settle run queues it.

Written, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_durable_timers
import pytest
from dotmac_money_flows import jobs
from dotmac_money_flows.manifest import module


@pytest.mark.parametrize(("waiting", "queued"), [(None, 0), (uuid4(), 1)])
def test_queued_only_where_a_charge_waits(monkeypatch, waiting, queued) -> None:
    asked: list = []
    monkeypatch.setattr(
        dotmac_durable_timers, "enqueue_task", lambda db, **kw: asked.append(kw)
    )
    db = SimpleNamespace(scalar=lambda statement: waiting)
    jobs._queue_settled(db, uuid4(), uuid4(), uuid4())
    assert len(asked) == queued


def test_the_task_is_declared() -> None:
    assert "settled" in {task.code for task in module.tasks}
