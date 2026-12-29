"""A polled list that keeps less than it was given (D-1547): no other field may
change, an error says nothing of the record, and a list without such a rule
stores what it did. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import flows
from dotmac_integration.polling import RecordNotKept, _kept_of
from dotmac_integration.spi import InboundEvent

_TYPED = "made-up typed text"
_PREPARED = SimpleNamespace(
    connector_key="made_up",
    config={},
    capability_id="made.up.v1",
    job_key="made_up",
)
_EVENT = InboundEvent(
    provider_event_id="made-up:1",
    event_type="made_up",
    payload={"name": _TYPED, "outcome": "rejected"},
)


def _with_rule(monkeypatch: pytest.MonkeyPatch, rule: Any) -> tuple[Any, ...]:
    flow = SimpleNamespace(resource="made_up", capability_id="made.up.v1", kept=rule)
    monkeypatch.setattr(flows, "flows_of", lambda *args: (flow,))
    return _kept_of(None, uuid4(), _PREPARED, (_EVENT,))  # type: ignore[arg-type]


def test_what_is_left_aside_is_no_part_of_the_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events, digests = _with_rule(
        monkeypatch,
        lambda db, tenant_id, said: flows.Kept({**said, "name": "-"}, ("name",)),
    )
    assert events[0].payload == {"name": "-", "outcome": "rejected"}
    assert digests == {0: {"outcome": "rejected"}}
    assert _EVENT.payload["name"] == _TYPED, "the connector's event was changed"


def test_a_list_without_a_rule_stores_what_came(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _with_rule(monkeypatch, None) == ((_EVENT,), {})


def test_a_rule_changes_nothing_it_did_not_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(RecordNotKept):
        _with_rule(
            monkeypatch,
            lambda db, tenant_id, said: flows.Kept(
                {**said, "outcome": "accepted"}, ("name",)
            ),
        )


def test_a_rule_that_fails_says_nothing_of_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails(db: Any, tenant_id: Any, said: Any) -> None:
        raise ValueError(said["name"])

    with pytest.raises(RecordNotKept) as refused:
        _with_rule(monkeypatch, fails)
    assert _TYPED not in str(refused.value)
    assert refused.value.__context__ is None and refused.value.__cause__ is None
