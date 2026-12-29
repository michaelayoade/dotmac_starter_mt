"""Confirmed attendance completes a course; taking it back takes back what came
only from it. Stand-ins; the SQL writer is not run here. Not yet run."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import dotmac_learning.attendance_completion as completes
import pytest

NOW = datetime(2026, 1, 7, tzinfo=UTC)


@pytest.fixture
def recompute(monkeypatch):
    asked = []

    def stub(db, command):
        asked.append(command.course_id)
        return SimpleNamespace(
            completion=SimpleNamespace(status=stub.status, id=uuid4())
        )

    stub.status, stub.asked = "in_progress", asked
    monkeypatch.setattr(completes, "recompute_completion", stub)
    return stub


def _db(*found, standing=()):
    answers = iter(found)
    return SimpleNamespace(
        scalar=lambda q: next(answers),
        scalars=lambda q: SimpleNamespace(all=lambda: list(standing)),
        add=lambda row: None,
        flush=lambda: None,
    )


def _ids():
    return {"tenant_id": uuid4(), "cohort_id": uuid4(), "person": uuid4()}


def _held():
    return SimpleNamespace(
        tenant_id=uuid4(),
        person_id=uuid4(),
        course_id=uuid4(),
        confirmed_at=NOW,
        confirmed_by=uuid4(),
        taken_back_at=None,
        ended_at=None,
        end_before=None,
    )


def test_a_confirmation_asks_for_the_recompute_once(recompute) -> None:
    said = dict(_ids(), course_id=uuid4(), by=uuid4(), now=NOW)
    assert completes.confirm(_db(None), **said)
    assert not completes.confirm(_db(_held()), **said)
    assert recompute.asked == [said["course_id"]]


def test_taking_back_ends_what_came_from_it_and_keeps_its_end_day(recompute) -> None:
    held = _held()
    certificate = SimpleNamespace(expires_at=None)
    completes.take_back(
        _db(None, None, certificate, standing=(held,)), now=NOW, **_ids()
    )
    assert certificate.expires_at == NOW and held.ended_at == NOW
    assert held.taken_back_at == NOW and held.end_before is None


def test_an_earlier_certificate_is_not_asked_for(recompute) -> None:
    # the query leaves out what was issued before the confirmation
    held = _held()
    completes.take_back(_db(None, None, None, standing=(held,)), now=NOW, **_ids())
    assert held.ended_at is None


def test_a_course_still_completed_keeps_its_certificate(recompute) -> None:
    recompute.status = "completed"
    held = _held()
    completes.take_back(_db(None, None, standing=(held,)), now=NOW, **_ids())
    assert recompute.asked == [held.course_id] and held.ended_at is None


def test_another_session_attended_keeps_the_confirmation(recompute) -> None:
    held = _held()
    completes.take_back(_db(uuid4(), standing=(held,)), now=NOW, **_ids())
    assert not recompute.asked and held.taken_back_at is None
