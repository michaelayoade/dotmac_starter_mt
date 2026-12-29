"""A stand-in who cannot act counts for nothing (S1): the approver is asked, and
those who may choose who are told."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_approvals import processes
from dotmac_kernel import access_holds, employment
from dotmac_kernel.testing.stand_ins import stand_in

PERSON, STAND_IN, TENANT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _people(*switched_on: uuid.UUID) -> Any:
    return SimpleNamespace(person_exists=lambda one: one in switched_on)


@pytest.fixture(autouse=True)
def _no_records(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(employment, "employment_road", lambda: None)
    monkeypatch.setattr(
        access_holds, "current", stand_in(access_holds.current, lambda *_: None)
    )


def test_a_switched_off_stand_in_cannot_stand() -> None:
    assert not processes._can_stand(None, TENANT, STAND_IN, _people(PERSON))


def test_a_stand_in_under_a_hold_cannot_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        access_holds, "current", stand_in(access_holds.current, lambda *_: object())
    )
    assert not processes._can_stand(None, TENANT, STAND_IN, _people(STAND_IN))


def test_a_stand_in_at_work_stands() -> None:
    assert processes._can_stand(None, TENANT, STAND_IN, _people(STAND_IN))
