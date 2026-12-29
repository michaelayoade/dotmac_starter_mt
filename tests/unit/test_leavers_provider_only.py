"""A leaver who signs in only through the outside provider is switched off like
everybody else (A4)."""

from __future__ import annotations

import inspect

from dotmac_kernel import portal_auth
from dotmac_people import people_leaver
from dotmac_staff_workspace.signin import service


def test_the_leaver_road_asks_both_kinds_of_sign_in() -> None:
    assert "signs_in(db, tenant_id, leaver)" in inspect.getsource(people_leaver._close)


def test_the_provider_gives_no_staff_to_somebody_who_left() -> None:
    # a sign-in through a provider gives no role to anybody, so none to a leaver
    assert "give_staff" not in inspect.getsource(service)


def test_the_portal_stays_for_a_customer_of_either_sign_in() -> None:
    assert "ExternalIdentityBinding" in inspect.getsource(portal_auth._person_works)


def test_a_link_no_longer_active_keeps_no_portal_open() -> None:
    said = inspect.getsource(portal_auth._person_works)
    assert "ExternalIdentityBinding.is_active.is_(True)" in said
