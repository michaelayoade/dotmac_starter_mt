"""Contacts, addresses and "New customer" are declared, not hand-written.
Written with the code; not yet run."""

from __future__ import annotations

from dotmac_customers import pages
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.manifest import module


def test_new_customer_is_an_action_of_the_list_under_the_change_right() -> None:
    action = {a.code: a for a in LIST_SPEC.actions}["create"]
    assert (action.on, action.permission) == ("list", "customers.manage")
    required = {f.name for f in action.fields if f.required}
    assert required == {"kind", "category"}


def test_contacts_and_addresses_have_their_lists_and_forms() -> None:
    for kind in (pages.CONTACTS, pages.ADDRESSES):
        assert kind.declared.spec in module.lists
        assert kind.data in module.datasets
        codes = {a.code for a in kind.declared.spec.actions}
        assert {"create", "change"} <= codes
    # what a contact or address is seen through, and the areas to pick from
    assert pages.CUSTOMER_DATA in module.datasets
    assert pages.PLACE_DATA in module.datasets


def test_every_change_asks_the_change_right() -> None:
    for kind in pages.KINDS:
        for action in kind.declared.spec.actions:
            assert "customers.manage" in str(action.permission), action.code


def test_an_existing_phone_or_e_mail_is_changed_through_the_record() -> None:
    for kind in (pages.CONTACTS, pages.PERSONS):
        codes = {a.code for a in kind.declared.spec.actions}
        assert {"change_phone", "change_email"} <= codes


def test_identity_details_go_to_no_role_that_is_held_today() -> None:
    spec = {p.code: p for p in module.permissions}["customers.identity"]
    assert spec.default_roles == ("identity_officer",)
    assert spec.sensitive
