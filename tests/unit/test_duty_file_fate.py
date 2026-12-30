"""A duty's file whose message can't say what became of it: never called not
sent, never sent twice."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import duty_file, sent
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_reporting import duty_files

NOW = datetime(2026, 3, 2, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sent, "company_day", lambda db, tenant, at: at.date())


@pytest.mark.parametrize(
    ("status", "age", "unsure", "said"),
    [
        ("sent", 0, False, "sent"),
        ("pending", 1, False, "waiting"),
        ("pending", 30, False, "unknown"),
        ("dead", 1, True, "unknown"),
        ("dead", 1, False, "failed"),
        ("failed", 30, False, "failed"),
        ("suppressed", 1, False, "failed"),
    ],
)
def test_what_became_of_a_message(
    monkeypatch: pytest.MonkeyPatch, status: str, age: int, unsure: bool, said: str
) -> None:
    found = SimpleNamespace(first=lambda: (status, NOW - timedelta(hours=age)))
    db = SimpleNamespace(execute=lambda query: found)
    monkeypatch.setattr(
        duty_files,
        "outcome_is_unknown",
        stand_in(duty_files.outcome_is_unknown, lambda *a: unsure),
    )
    maker = duty_files._Maker()
    assert maker.state(db, uuid.uuid4(), uuid.uuid4(), NOW) == said


def test_a_message_no_longer_there_is_not_called_not_sent() -> None:
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(first=lambda: None))
    maker = duty_files._Maker()
    assert maker.state(db, uuid.uuid4(), uuid.uuid4(), NOW) == "unknown"


@pytest.mark.parametrize("day", [None, NOW.date() + timedelta(1)])
def test_it_went_needs_the_day_it_went(day: date | None) -> None:
    ctx = SimpleNamespace(now=NOW, db=None, tenant_id=uuid.uuid4())
    with pytest.raises(BadRequestError):
        sent.said_it_went(ctx, SimpleNamespace(), sent_on=day)


@pytest.mark.parametrize(
    ("status", "goes"),
    [(None, True), ("on_its_way", True), ("preparing", False), ("sent", False)],
)
def test_the_old_message_of_a_file_gone_back_never_goes(
    status: str | None, goes: bool
) -> None:
    db = SimpleNamespace(scalar=lambda query: status)
    assert (sent.withdrawn(db, uuid.uuid4(), uuid.uuid4()) is None) is goes


@pytest.mark.parametrize("state", ["waiting", "sent", "failed"])
def test_a_person_says_nothing_while_the_mail_can(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    maker = SimpleNamespace(state=lambda *a: state)
    monkeypatch.setattr(duty_file, "_maker", lambda: maker)
    row = SimpleNamespace(dispatch_id=uuid.uuid4())
    with pytest.raises(duty_file.FileRefused):
        duty_file.may_be_said(None, uuid.uuid4(), row, NOW)
