"""The steps of a customer and who has which mark. Written, not run."""

from dotmac_customers import points, service
from dotmac_customers.contracts import AccountStatus
from dotmac_customers.models import CUSTOMER_STEPS
from dotmac_customers.openers import CONTACT_OPENER, CUSTOMER_OPENER


def test_only_reopen_leaves_closed() -> None:
    assert [s.code for s in CUSTOMER_STEPS if "closed" in s.from_states] == ["reopen"]
    assert service._TRANSITIONS[AccountStatus.CLOSED] == frozenset()


def test_ending_steps_ask_a_reason() -> None:
    needed = {s.code for s in CUSTOMER_STEPS if s.reason}
    assert {"suspend", "block", "disable", "close", "reopen"} <= needed


def test_a_contact_opens_no_identity_details() -> None:
    assert CONTACT_OPENER.identity_right == ""
    assert CUSTOMER_OPENER.identity_right == "customers.identity"


def test_customers_offers_only_its_own_mark_and_use() -> None:
    assert points.TICKETS_VISITS.code == "tickets_visits"
    assert points.POST.code == "post"
