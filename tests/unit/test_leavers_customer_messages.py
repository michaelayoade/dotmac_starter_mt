"""A leaver or suspended person who is also a customer still gets the messages a
customer gets (W7)."""

from __future__ import annotations

import inspect

from dotmac_template_studio import notice_service, notices


def test_customer_audiences_ask_the_portals_rule() -> None:
    assert "customer" in notice_service._CUSTOMER_AUDIENCES
    assert "person_works" in inspect.getsource(notice_service._customers_still)


def test_an_address_is_found_for_who_is_still_a_customer() -> None:
    for read in (notices.screen_address, notices.reach_address):
        assert "_still_reached()" in inspect.getsource(read)
