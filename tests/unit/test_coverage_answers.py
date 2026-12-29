"""An area named for a place covers it; nothing recorded is never a no."""

from __future__ import annotations

from uuid import uuid4

from dotmac_qualification import answers, coverage
from dotmac_qualification.models import CoverageAnswer, CoverageArea, NetworkState

NOWHERE = (999.0, 999.0)


def test_an_area_named_for_a_place_needs_no_border() -> None:
    place = uuid4()
    area = CoverageArea(
        name="a",
        border=[],
        place_id=place,
        serviceable=True,
        network=NetworkState.READY,
        has_room=True,
        is_active=True,
        priority=0,
    )
    hit = coverage.judge([area], NOWHERE, places=frozenset({place}))
    assert hit.answer == CoverageAnswer.YES
    assert coverage.judge([area], NOWHERE).answer == CoverageAnswer.CHECK


def test_without_a_point_a_most_km_answers_neither_yes_nor_no() -> None:
    place = uuid4()
    for serviceable in (True, False):
        area = CoverageArea(
            name="a",
            border=[[1.0, 1.0], [1.0, 2.0], [2.0, 2.0]],
            max_km=1,
            place_id=place,
            serviceable=serviceable,
            network=NetworkState.READY,
            has_room=True,
            is_active=True,
            priority=0,
        )
        hit = coverage.judge([area], None, places=frozenset({place}))
        assert hit.answer == CoverageAnswer.CHECK


def test_with_no_area_recorded_there_is_no_opinion() -> None:
    class Empty:
        def scalar(self, statement):
            return None

    assert answers.ForSales().answer(Empty(), uuid4(), uuid4()) is None
