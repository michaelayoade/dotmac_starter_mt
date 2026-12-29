"""Coverage: the border, the answer and why, and the distances."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_qualification import coverage, reach
from dotmac_qualification.contracts import QualificationError
from dotmac_qualification.models import (
    CoverageAnswer,
    CoverageArea,
    CoverageReason,
    NetworkState,
)

# made-up places near the equator
SQUARE = "0, 0\n0, 1\n1, 1\n1, 0"
TWO = SQUARE + "\n\n5, 5\n5, 6\n6, 6"


def _area(**changed: object) -> CoverageArea:
    values: dict[str, object] = {
        "name": "a",
        "border": coverage.read_border(TWO),
        "serviceable": True,
        "network": NetworkState.READY,
        "has_room": True,
        "is_active": True,
        "priority": 0,
    }
    return CoverageArea(**{**values, **changed})


def test_a_border_has_pieces_of_three_points_or_more() -> None:
    assert len(coverage.read_border(TWO)) == 2
    for wrong in ("", "0, 0\n1, 1", "a, b\n0, 0\n1, 1"):
        with pytest.raises(QualificationError):
            coverage.read_border(wrong)


@pytest.mark.parametrize(
    "changed,answer,reason",
    [
        ({}, CoverageAnswer.YES, None),
        ({"serviceable": False}, CoverageAnswer.NO, CoverageReason.NOT_SOLD_HERE),
        (
            {"network": NetworkState.PLANNED},
            CoverageAnswer.MUST_BE_BUILT,
            CoverageReason.NOT_BUILT_YET,
        ),
        ({"has_room": False}, CoverageAnswer.NO, CoverageReason.NO_CAPACITY),
        ({"max_km": Decimal("0.1")}, CoverageAnswer.NO, CoverageReason.TOO_FAR),
        ({"is_active": False}, CoverageAnswer.CHECK, CoverageReason.NO_COVERAGE),
    ],
)
def test_the_answer_and_why(
    changed: dict[str, object],
    answer: CoverageAnswer,
    reason: CoverageReason | None,
) -> None:
    verdict = coverage.judge([_area(**changed)], (0.1, 0.1))
    assert (verdict.answer, verdict.reason) == (answer, reason)


def test_distance_is_in_metres() -> None:
    assert 110_000 < reach.metres_between((0, 0), (0, 1)) < 112_000
