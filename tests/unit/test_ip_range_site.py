"""A range for customers is asked its site, and says so when it has none."""

from __future__ import annotations

import pytest
from dotmac_ipam import acts, definitions
from dotmac_ipam.errors import IpamConflict, IpamError
from dotmac_kernel.lists import ActionRefused


@pytest.mark.parametrize(
    ("raised", "words"),
    [
        (IpamError("x", code="ipam.site_required"), acts.NEEDS_SITE),
        (IpamConflict("x", code="ipam.site_immutable"), acts.SITE_KEPT),
        (IpamConflict("x", code="ipam.pool_overlap"), acts.OVERLAPS),
    ],
)
def test_a_refused_range_is_told_in_words(raised, words) -> None:
    with pytest.raises(ActionRefused) as told, definitions._said():
        raise raised
    assert told.value.word == words


def test_another_refusal_is_not_reworded() -> None:
    with pytest.raises(IpamError), definitions._said():
        raise IpamError("x")


def test_the_range_form_asks_the_site() -> None:
    column = definitions.IpPool.__table__.c["site_ref"]
    assert column.nullable
