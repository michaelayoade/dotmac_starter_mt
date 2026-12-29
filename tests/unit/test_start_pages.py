"""The ready starting pages: their own right each, a person's own choice of
blocks, and only figures of lists."""

from __future__ import annotations

from dotmac_staff_workspace import start_pages
from dotmac_staff_workspace.pages import pages_module


def test_each_page_has_its_own_right_given_to_nobody_but_the_administrator() -> None:
    rights = {p.read for p in start_pages.PAGES}
    assert len(rights) == len(start_pages.PAGES) == 4
    assert all(p.default_roles == ("admin",) for p in start_pages.PERMISSIONS)
    assert rights <= {p.code for p in pages_module.permissions}
    assert [item.required_any_permissions for item in start_pages.NAVIGATION] == [
        (p.read,) for p in start_pages.PAGES
    ]


def test_a_person_chooses_among_every_block_of_a_page() -> None:
    kept = {c.code for c in pages_module.column_catalogues}
    assert {p.code for p in start_pages.PAGES} <= kept
    for page, catalogue in zip(start_pages.PAGES, start_pages.CATALOGUES, strict=True):
        assert [c.key for c in catalogue.columns] == [p.key for p in page.parts]
