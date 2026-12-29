"""The words for sending a record from a portal. New tests, unrun."""

from __future__ import annotations

import pytest
from dotmac_kernel.doctype import KindError, shown_to
from dotmac_kernel.web_surfaces import RESELLER


def test_a_sent_record_says_who_holds_it() -> None:
    for account in ("", "id"):
        with pytest.raises(KindError):
            shown_to(RESELLER, fields=("name",), account=account, creates=("name",))


def test_nobody_gives_what_they_do_not_see() -> None:
    with pytest.raises(KindError):
        shown_to(RESELLER, fields=("name",), account="account_id", creates=("other",))


def test_a_list_can_have_a_name_of_its_own() -> None:
    said = shown_to(RESELLER, fields=("name",), account="id", named="My customers")
    assert said.named == "My customers" and said.creates == ()
