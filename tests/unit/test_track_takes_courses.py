"""D-1794: a track's courses are added and reordered on the track."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_learning import records, tracks

FIRST, SECOND, THIRD = uuid4(), uuid4(), uuid4()


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    track = SimpleNamespace(id=uuid4(), status="active")
    monkeypatch.setattr(records, "_track", lambda ctx, record_id: track)
    monkeypatch.setattr(records, "_course", lambda ctx, chosen: chosen)
    held = [(SimpleNamespace(course_id=one), "title") for one in (FIRST, SECOND)]
    monkeypatch.setattr(records, "_courses_of", lambda ctx, track_id: held)
    return SimpleNamespace(tenant_id=uuid4(), db=object())


def test_a_course_is_added_for_the_class_said(ctx, monkeypatch) -> None:
    said = []
    monkeypatch.setattr(
        tracks, "add_courses_to_cohort_track", lambda db, command: said.append(command)
    )
    cohort = uuid4()
    records.add_track_course(ctx, "id", {"class": str(cohort), "course": THIRD})
    assert said[0].cohort_id == cohort and said[0].course_ids == (THIRD,)
    assert said[0].pacing_default_open is False


def test_a_course_the_track_holds_is_refused(ctx) -> None:
    with pytest.raises(ConflictError):
        records.add_track_course(ctx, "id", {"class": str(uuid4()), "course": FIRST})


def test_moving_keeps_the_others_in_order(ctx, monkeypatch) -> None:
    said = []
    monkeypatch.setattr(
        tracks, "reorder_track_courses", lambda db, command: said.append(command)
    )
    records.move_track_course(ctx, "id", {"course": SECOND, "place": "1"})
    assert said[0].ordered_course_ids == (SECOND, FIRST)


@pytest.mark.parametrize("course, place", [(THIRD, "1"), (FIRST, "3")])
def test_a_move_off_the_track_is_refused(ctx, course, place) -> None:
    with pytest.raises(ConflictError):
        records.move_track_course(ctx, "id", {"course": course, "place": place})


def test_both_actions_ask_the_tracks_change_right() -> None:
    assert [one.rights for one in records.TRACK_ACTIONS] == [
        "learning.track.change",
        "learning.track.change",
    ]
