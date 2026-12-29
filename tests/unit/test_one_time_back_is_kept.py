"""Who said what became of a one-time price, and why (D-1878). Written, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_subscriptions import pages


def test_the_line_holds_person_choice_and_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = SimpleNamespace(setup_back=None)
    written: list[dict[str, object]] = []
    monkeypatch.setattr(
        pages, "_one_time_choices", lambda ctx, record: [("keep", "Keep")]
    )
    monkeypatch.setattr(
        pages, "write_audit_event", lambda db, **line: written.append(line)
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda _: contract, flush=lambda: None),
        tenant_id=uuid4(),
        actor_id=uuid4(),
    )
    record = uuid4()

    say = vars(pages)["_say_one_time_back"]
    say(ctx, record, {"what": "keep", "why": "installed"})

    (line,) = written
    assert line["actor_id"] == str(ctx.actor_id)
    assert line["action"] == pages.ONE_TIME_EVENT
    assert line["details"] == {"one_time": "keep", "why": "installed"}
