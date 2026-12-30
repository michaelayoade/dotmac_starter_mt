"""A list's filter form is drawn whatever the list declares.

105 of 524 lists declared more than three common filters, and a choice may have
nothing to choose yet: each made the whole page answer 500.
"""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace.list_view import filter_definition
from dotmac_ui.lists import ListDefinition, ListFieldDefinition


def _filter(key: str, **more: object) -> FilterSpec:
    return FilterSpec(key, LocalizedText(f"made_up.{key}", key.title()), **more)


def _drawn(*filters: FilterSpec, held: tuple[str, ...] = (), **asked: str):
    definition = ListDefinition(
        key="made_up",
        fields=(
            ListFieldDefinition("name", "Name", sortable=True, searchable=True),
            *(ListFieldDefinition(f.key, f.key, filterable=True) for f in filters),
        ),
        default_sort="name",
    )
    form = filter_definition(
        SimpleNamespace(filters=filters),
        SimpleNamespace(can=held.__contains__),
        definition,
        lambda text: text.default,
        search_label="Search",
        apply_label="Apply",
        clear_label="Clear",
        chosen=asked,
    )
    view = form.bind(
        base_url="/p", query=definition.build_query(search="", filters=asked)
    )
    return {f.key: f for f in view.fields if f.kind != "search"}


def _first(fields) -> list[str]:
    return [key for key, field in fields.items() if field.primary]


def test_the_first_three_common_filters_stand_in_the_first_row() -> None:
    fields = _drawn(*(_filter(key) for key in ("one", "two", "three", "four", "five")))
    assert list(fields) == ["one", "two", "three", "four", "five"]
    assert _first(fields) == ["one", "two", "three"]


def test_a_filter_the_person_may_not_use_takes_no_place() -> None:
    given = (
        _filter("one", permission="made_up.read"),
        *(_filter(key) for key in ("two", "three", "four", "five")),
    )
    assert _first(_drawn(*given)) == ["two", "three", "four"]
    held = _drawn(*given, held=("made_up.read",))
    assert _first(held) == ["one", "two", "three"]


def test_a_choice_with_nothing_to_choose_is_not_drawn() -> None:
    empty = _filter("group", kind="choice", options=lambda ctx: ())
    assert list(_drawn(_filter("one"), empty)) == ["one"]


def test_a_value_in_the_address_stays_drawn_to_be_taken_off() -> None:
    empty = _filter("group", kind="choice", options=lambda ctx: ())
    fields = _drawn(_filter("one"), empty, group="gone")
    assert fields["group"].value == "gone"
