"""The open page starts off and takes only a point. Written new, not run."""

from __future__ import annotations

import pytest
from dotmac_kernel.access_links import LinkRefused
from dotmac_qualification import open_page


def test_the_open_page_has_a_switch_of_its_own_and_asks_no_code() -> None:
    assert not open_page.OPEN.always_open
    assert open_page.OPEN.follows is None


@pytest.mark.parametrize("said", ["", "here", "91, 0", "nan, 3", "1 2 3"])
def test_what_is_no_point_is_refused(said: str) -> None:
    with pytest.raises(LinkRefused):
        open_page._point(said)
