"""A walk may put a record there itself only when no page makes one (D-1767)."""

from __future__ import annotations

from scripts.walk_presses import made_by_no_page

_JOB = "example.jobs:run"


def test_a_kind_only_the_program_makes_is_made_by_no_page() -> None:
    assert made_by_no_page((_JOB, "example.kind.take"), {"example.kind.take"}, set())


def test_a_kind_whose_list_offers_new_is_made_on_a_page() -> None:
    assert not made_by_no_page((_JOB,), set(), {"create", "change"})


def test_a_form_named_among_the_makers_is_a_page() -> None:
    assert not made_by_no_page((_JOB, "example.kind.create"), set(), set())


def test_a_kind_that_names_no_maker_is_not_said_to_be_made_by_no_page() -> None:
    assert not made_by_no_page((), set(), set())
