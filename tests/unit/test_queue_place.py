"""A waiting visitor is told a place, never a time (written, not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox.webchat import ports, settings
from dotmac_inbox_operations.screens import assignment


def test_without_a_queue_there_is_no_place() -> None:
    ports.install_queue_place(None)
    assert ports.queue_place(None, None, None) is None


def test_the_place_is_the_queues_answer_and_can_be_switched_off() -> None:
    ports.install_queue_place(lambda db, tenant, conversation: 3)
    try:
        assert ports.queue_place(None, None, None) == 3
    finally:
        ports.install_queue_place(None)
    assert settings.QUEUE_PLACE in settings.ALL
    assert settings.QUEUE_PLACE not in settings.LIMITS


def test_one_ahead_is_place_two() -> None:
    conversation = uuid4()
    db = SimpleNamespace(execute=lambda _query: [(str(conversation), 1)])
    assert assignment.place(db, uuid4(), conversation) == 2


def test_one_that_waits_nowhere_has_no_place() -> None:
    db = SimpleNamespace(execute=lambda _query: [])
    assert assignment.place(db, uuid4(), uuid4()) is None
