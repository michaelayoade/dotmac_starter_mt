"""The pass mark and the weight stay once somebody has handed in (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_learning.references import _refuse_marks_change


def _db(handed_in: bool) -> SimpleNamespace:
    return SimpleNamespace(scalar=lambda query: uuid4() if handed_in else None)


def _row() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), pass_threshold=0.5, weight=1.0
    )


@pytest.mark.parametrize("supplied", [{"pass_threshold": 0.6}, {"weight": 2.0}])
def test_another_mark_is_refused_after_a_submission(supplied) -> None:
    with pytest.raises(ValueError, match="fixed once somebody has handed in"):
        _refuse_marks_change(_db(True), _row(), supplied)
    _refuse_marks_change(_db(False), _row(), supplied)


def test_restating_what_is_held_is_allowed() -> None:
    held = {"pass_threshold": 0.5, "weight": 1.0, "title": "Other"}
    _refuse_marks_change(_db(True), _row(), held)
