"""D-958: who may not work gets no staff message without a way in, however the
hold was placed. Leave is not such a hold. Not run."""

from __future__ import annotations

import pytest
from dotmac_expenses import paid_notices
from dotmac_kernel import access_holds
from dotmac_template_studio import notices


def _says(read_only: bool, own_only: bool) -> bool:
    """The condition `suspended` asks, on one hold's two marks."""
    clauses = access_holds._SHUT_OUT.clauses
    values = {"own_only": own_only, "read_only": read_only}
    return any(
        values[clause.left.name] is (clause.right.__class__.__name__ == "True_")
        for clause in clauses
    )


@pytest.mark.parametrize(
    ("read_only", "own_only", "listed"),
    [
        (True, True, True),  # suspended here
        (False, False, True),  # held completely: another application, a leaver
        (True, False, False),  # on leave
    ],
)
def test_which_holds_leave_staff_messages_out(
    read_only: bool, own_only: bool, listed: bool
) -> None:
    assert _says(read_only, own_only) is listed


def test_ones_own_paid_claim_is_said_by_the_private_word() -> None:
    """Not read in the messages with its details: the date-only mail to a
    confirmed private address stands in its place."""
    assert not paid_notices.PAID.way_in
    assert paid_notices.PAID.own_money
    assert notices.OWN_MONEY.privately
