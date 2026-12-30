"""What a ticket is about is judged on the cleaned text."""

from __future__ import annotations

import pytest
from dotmac_kernel.exceptions import BadRequestError
from dotmac_ticketing.contracts import LinkRef
from dotmac_ticketing.service import check_link


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_text_is_no_link(blank: str) -> None:
    with pytest.raises(BadRequestError):
        check_link(LinkRef("station", ref_text=blank))


def test_text_is_stored_in_one_form() -> None:
    link = LinkRef("station", ref_text="  North   mast ")
    check_link(link)
    assert link.ref_text == "North mast"
