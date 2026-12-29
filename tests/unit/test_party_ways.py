"""Phones, e-mails and identity details are changed by declared actions, and a
main e-mail somebody signs in with counts only once verified."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_party.identity_record import IDENTITY
from dotmac_party.lists import WAYS
from dotmac_party.manifest import module


def test_a_phone_or_e_mail_is_added_verified_made_main_and_ended() -> None:
    spec = WAYS.declared.spec
    assert {a.code for a in spec.actions} >= {
        "create",
        "change",
        "verify",
        "make_main",
        "end",
    }


def test_the_identity_number_is_shown_to_nobody_until_given() -> None:
    (said,) = (p for p in module.permissions if p.code == "party.identity.show")
    assert said.default_roles == ("party.identity.show",)


def test_personal_details_are_never_chosen_by_default() -> None:
    for name in ("birth_date", "gender_said", "tax_reference"):
        (column,) = (c for c in IDENTITY.data.columns if c.name == name)
        assert column.private
        assert not IDENTITY.data.allows(name, Use.FILE)
