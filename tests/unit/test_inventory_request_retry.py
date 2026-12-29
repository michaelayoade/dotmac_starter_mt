"""One request that lacks something does not hold back the others."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dotmac_inventory import requests
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setattr(requests, "conflict_savepoint", lambda _: nullcontext())
    monkeypatch.setattr(requests, "outstanding", lambda *_: [])
    return SimpleNamespace(db=None, tenant_id=uuid.uuid4())


def _request() -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), status=requests.RequestStatus.APPROVED)


def test_a_request_with_something_missing_waits_for_the_next_run(
    ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    lacking, whole = _request(), _request()
    done = []

    def carry_out(_, model, step, record_id, *, key) -> None:
        if record_id == lacking.id:
            raise ConflictError("Something is missing.", code="incomplete")
        done.append(record_id)

    monkeypatch.setattr(requests, "carry_out", carry_out)
    found = [
        requests.keep_with_movements(ctx, x, Key("job", "run"))
        for x in (lacking, whole)
    ]

    assert found == [False, True] and done == [whole.id]


def test_any_other_refusal_still_stops(ctx, monkeypatch: pytest.MonkeyPatch) -> None:
    def carry_out(*_, **__) -> None:
        raise ConflictError("The month is closed.", code="blocked")

    monkeypatch.setattr(requests, "carry_out", carry_out)

    with pytest.raises(ConflictError):
        requests.keep_with_movements(ctx, _request(), Key("job", "run"))
