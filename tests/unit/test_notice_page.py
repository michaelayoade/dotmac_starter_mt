"""A notice names a page; delivery makes the address for whoever reads it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import page_addresses as pages


@pytest.fixture(autouse=True)
def _own_registry() -> Iterator[None]:
    stores = (
        pages._KIND_PAGES,
        pages._EXPECTED,
        pages._ROUTE_PAGES,
        pages._EXPECTED_ROUTES,
        pages._FACET_PREFIXES,
        pages._OUTSIDE_ROUTES,
    )
    held = [store.copy() for store in stores]
    prefix = list(pages._PREFIX)
    for store in stores:
        store.clear()
    pages.set_facet_prefix(pages.STAFF_FACET, "/staff")
    yield
    pages._PREFIX[:] = prefix
    for store, was in zip(stores, held, strict=True):
        store.clear()
        store.update(was)


def test_a_named_route_carries_the_staff_prefix() -> None:
    pages.set_route_page("things.all", "/things")
    page = pages.notice_page("things.all", query="mine=1")
    assert pages.reader_page(page, staff=True) == "/staff/things?mine=1"


def test_a_record_of_a_kind() -> None:
    pages.set_kind_page("thing", "/things/all")
    page = pages.NoticePage(kind="thing").of("a b")
    assert pages.reader_page(page, staff=True) == "/staff/things/all/a%20b"


def test_who_is_not_staff_never_gets_a_staff_page() -> None:
    pages.set_route_page("things.all", "/things")
    assert pages.reader_page(pages.notice_page("things.all"), staff=False) == ""


def test_an_outside_reader_gets_the_page_named_for_them() -> None:
    pages.set_facet_prefix("customer_portal", "/my/")
    pages.set_route_page("things.all", "/things")
    pages.set_route_page("things.mine", "/things/mine", facet="customer_portal")
    page = pages.NoticePage(
        route="things.all", outside=pages.NoticePage(route="things.mine")
    )
    assert pages.reader_page(page, staff=False) == "/my/things/mine"


def test_the_start_names_a_route_nothing_answers() -> None:
    pages.notice_page("things.lost")
    pages.set_route_page("things.gone", "/things/gone")
    pages.notice_page("things.gone")
    assert pages.unanswered_pages(frozenset({"/staff/things"})) == (
        "/staff/things/gone",
        "things.lost (a notice names it)",
    )


def test_a_staff_page_named_for_an_outsider_is_never_given() -> None:
    pages.set_route_page("things.all", "/things")
    pages.set_route_page("things.too", "/things/too")
    page = pages.notice_page("things.all", outside="things.too")
    assert pages.reader_page(page, staff=False) == ""
    served = frozenset({"/staff/things", "/staff/things/too"})
    assert pages.unanswered_pages(served) == (
        "things.too (a staff page named for an outsider)",
    )


def test_a_kind_of_record_is_never_an_outsiders_page() -> None:
    pages.set_kind_page("thing", "/things/all")
    page = pages.NoticePage(kind="thing", outside=pages.NoticePage(kind="thing"))
    assert pages.reader_page(page.of("1"), staff=False) == ""
