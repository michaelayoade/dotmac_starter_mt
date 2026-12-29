"""Where a record's page is, for lists and mails."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_banking.models import Payee
from dotmac_kernel import page_addresses as pages
from dotmac_kernel.doctype_resource import resource


@pytest.fixture(autouse=True)
def _own_registry() -> Iterator[None]:
    held = (list(pages._PREFIX), dict(pages._KIND_PAGES), set(pages._EXPECTED))
    pages._PREFIX.clear()
    pages._KIND_PAGES.clear()
    pages._EXPECTED.clear()
    yield
    pages._PREFIX[:] = held[0]
    pages._KIND_PAGES.clear()
    pages._KIND_PAGES.update(held[1])
    pages._EXPECTED.clear()
    pages._EXPECTED.update(held[2])


def test_the_address_carries_the_apps_prefix() -> None:
    pages.set_staff_prefix("/staff/")
    pages.set_kind_page("thing", "/things/all")
    assert pages.page_of("a b", kind="thing") == "/staff/things/all/a%20b"
    assert pages.page_of("7", link="/things/own/{subject_id}") == "/staff/things/own/7"
    assert pages.page_of("7", kind="nothing") == ""
    assert pages.page_of("7") == ""


def test_an_expected_page_no_route_answers_is_named() -> None:
    pages.set_staff_prefix("/staff")
    pages.expect_page(link="/things/typed/{subject_id}")
    pages.expect_page(link="/elsewhere/{subject_id}")  # a part not served
    served = frozenset({"/staff/things/all/{record_id}"})
    assert pages.unanswered_pages(served) == ("/staff/things/typed/{subject_id}",)
    assert not pages.unanswered_pages(served | {"/staff/things/typed/{thing_id}"})


def test_a_resource_says_its_pages_address_with_no_map() -> None:
    made = resource(Payee)
    assert pages.page_of("7", kind=Payee.__kind__.code) == f"{made.kind.address}/7"


def test_the_start_names_a_record_page_with_no_address() -> None:
    pages.set_kind_page("linked", "/things/all")
    records = frozenset({"linked", "lost"})
    assert pages.unanswered_pages(frozenset(), records) == (
        "lost (a record page with no address)",
    )


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [("/admin", "/admin/things/own/7"), ("/office", "/office/things/own/7")],
)
def test_the_whole_address_word_for_word(prefix: str, expected: str) -> None:
    pages.set_staff_prefix(prefix)
    assert pages.page_of("7", link="/things/own/{subject_id}") == expected
