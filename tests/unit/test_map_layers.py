"""Positions and lines are checked when they are written."""

from __future__ import annotations

import pytest
from dotmac_kernel.field_cleaning import clean_path, clean_point


def test_a_point_is_kept_in_one_form():
    assert clean_point(" 6.5 , 3.25 ") == "6.500000,3.250000"


@pytest.mark.parametrize("said", ["91,0", "0,181", "nan,0", "1", "a,b"])
def test_what_is_no_point_is_refused(said):
    with pytest.raises(ValueError):
        clean_point(said)


def test_a_line_has_two_points_or_more():
    assert clean_path("1,2;3,4").count(";") == 1
    with pytest.raises(ValueError):
        clean_path("1,2")
