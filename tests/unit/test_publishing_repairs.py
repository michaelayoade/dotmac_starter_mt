"""The three repairs before a connection may publish (written new, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_publishing import connection_uses, page, record_kinds
from dotmac_publishing.lifecycle import DeliveryState


def test_no_key_may_say_that_a_post_is_out_or_is_not() -> None:
    right = next(
        one for one in record_kinds.RIGHTS if one.code == "publishing.release.change"
    )
    assert right.sensitive  # a sensitive right is refused to every key


def _ctx(rows: list) -> SimpleNamespace:
    db = SimpleNamespace(execute=lambda _: SimpleNamespace(all=lambda: rows))
    return SimpleNamespace(db=db, tenant_id=uuid4())


def test_what_is_still_to_come_there_is_named_before_what_is_out() -> None:
    day = datetime(2030, 3, 4, tzinfo=UTC)
    out = (DeliveryState.PUBLISHED, day, day)
    planned = (DeliveryState.PENDING, day, day)
    unanswered = (DeliveryState.INTENT_PUBLISHED, day, day)
    assert page._earlier(_ctx([]), "s", "t") == ""
    assert "planned" in page._earlier(_ctx([out, planned]), "s", "t")
    assert "on its way" in page._earlier(_ctx([out, unanswered]), "s", "t")
    assert "published" in page._earlier(_ctx([out]), "s", "t")


def test_a_connection_says_what_is_still_to_go_to_it() -> None:
    holder = connection_uses.HOLDS_CONNECTIONS.target
    db = SimpleNamespace(scalar=lambda _: 2)
    assert holder.uses(db, uuid4(), uuid4()) == [
        ("publications planned or on their way", 2, "")
    ]


def test_only_a_cancellation_at_the_same_connection_lets_now_go_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def scalar(statement) -> int:
        asked.append(str(statement))
        return 1  # one cancelled, then: this very request is there already

    words = SimpleNamespace(source_ref="s", digest="d")
    monkeypatch.setattr(page, "_chosen", lambda *_: (words, "t", "T", None))
    monkeypatch.setattr(page, "confirm_worked", lambda: None)
    monkeypatch.setattr(page, "service_acting", lambda _: None)
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=scalar), tenant_id=uuid4(), can=lambda _: True
    )
    with pytest.raises(ActionRefused):
        page._publish(ctx, {})
    assert "target_ref" in asked[0]
