"""A lead form asks what an enquiry needs, and thanks nobody for less (D-592)."""

import pytest
from dotmac_sales.public_intake import LEAD_HAND_IN


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"name": "Ada"},
        {"email": "ada@example.com"},
        {"name": " ", "phone": "+15550100"},
        {"name": "Ada", "email": "not an address", "phone": "+15550100"},
    ],
)
def test_answers_that_can_make_no_enquiry_are_refused(
    answers: dict[str, str],
) -> None:
    assert LEAD_HAND_IN.refuses(answers)


@pytest.mark.parametrize("way", [{"email": "ada@example.com"}, {"phone": "+15550100"}])
def test_a_name_and_one_way_to_reach_them_is_enough(way: dict[str, str]) -> None:
    assert LEAD_HAND_IN.refuses({"name": "Ada", **way}) == ""


def test_the_form_must_ask_for_a_name_and_a_way() -> None:
    assert LEAD_HAND_IN.needs == (("name",), ("email", "phone"))
    assert LEAD_HAND_IN.needs_said
