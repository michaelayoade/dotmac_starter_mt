"""Customer care's acceptance of a new service: the steps, and that nothing
waits unless the company chose it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_services import acceptance
from dotmac_services.contracts import Acceptance, Conflict
from dotmac_services.models import ServiceInstance

_NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _service(state: Acceptance | None) -> ServiceInstance:
    return ServiceInstance(id=uuid.uuid4(), tenant_id=uuid.uuid4(), acceptance=state)


def _say(row: ServiceInstance, was: Acceptance, now_is: Acceptance, **more) -> None:
    more = {"words": "", "needs_words": False} | more
    acceptance.say(row, was=was, now_is=now_is, by="Ada", now=_NOW, **more)


def test_it_is_accepted_once() -> None:
    row = _service(Acceptance.WAITING)
    _say(row, Acceptance.WAITING, Acceptance.ACCEPTED)
    assert row.acceptance == Acceptance.ACCEPTED
    assert (row.acceptance_by, row.acceptance_at) == ("Ada", _NOW)
    with pytest.raises(Conflict):
        _say(row, Acceptance.WAITING, Acceptance.ACCEPTED)


def test_needing_attention_says_why_and_comes_back() -> None:
    row = _service(Acceptance.WAITING)
    with pytest.raises(Conflict):
        _say(row, Acceptance.WAITING, Acceptance.NEEDS_ATTENTION, needs_words=True)
    _say(
        row,
        Acceptance.WAITING,
        Acceptance.NEEDS_ATTENTION,
        words="No signal upstairs",
        needs_words=True,
    )
    assert row.acceptance_words == "No signal upstairs"
    _say(
        row,
        Acceptance.NEEDS_ATTENTION,
        Acceptance.WAITING,
        words="Seen to",
        needs_words=True,
    )
    assert row.acceptance == Acceptance.WAITING


def test_an_ended_service_waits_for_nobody() -> None:
    waiting, accepted = _service(Acceptance.WAITING), _service(Acceptance.ACCEPTED)
    acceptance.ended(waiting)
    acceptance.ended(accepted)
    assert waiting.acceptance is None
    assert accepted.acceptance == Acceptance.ACCEPTED


def test_nothing_waits_unless_the_company_chose_it() -> None:
    assert acceptance.NEW_SERVICES_WAIT.default is False
