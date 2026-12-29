"""A part given back from a material request."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_inventory import requests
from dotmac_kernel.exceptions import ConflictError

CTX = SimpleNamespace(db=None, tenant_id=uuid.uuid4())


def _one_came_back_whole(monkeypatch: pytest.MonkeyPatch, open_ones: int) -> list:
    done, left = uuid.uuid4(), [uuid.uuid4() for _ in range(open_ones)]
    drafted: list = []

    def back(ctx: object, issue_id: uuid.UUID, values: object) -> None:
        if issue_id == done:
            raise ConflictError("All of it has come back.", code="blocked")
        drafted.append(issue_id)

    monkeypatch.setattr(requests, "_lines", lambda *_: [])
    monkeypatch.setattr(requests, "_issues_of", lambda *_: [done, *left])
    monkeypatch.setattr(requests, "return_to_store", back)
    requests.give_back(CTX, uuid.uuid4(), {})
    assert drafted == left
    return drafted


def test_an_issue_that_came_back_whole_is_passed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert len(_one_came_back_whole(monkeypatch, 2)) == 2


def test_nothing_left_to_return_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConflictError, match="left to return"):
        _one_came_back_whole(monkeypatch, 0)
