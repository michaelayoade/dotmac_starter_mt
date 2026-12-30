"""What a list's page draws before its rows: its definition and its filter form,
of every list a package declares. A list of more than three common filters, or
of a field named as the page's own state, answered 500 at every visit."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import PAGE_STATE, FilterSpec, ListSpec, ListSpecError
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import STAFF, LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec
from dotmac_staff_workspace import list_view
from dotmac_staff_workspace.list_runtime import EXTRA_KEYS, list_definition
from dotmac_ui.filters import MAX_PRIMARY_CONTROLS, FilterFormView


def _text(word: object) -> str:
    assert isinstance(word, LocalizedText)
    return word.default


def _lists() -> list[tuple[ListSpec, ColumnCatalogueSpec]]:
    from app.example.assembly import assembly

    manifests = [one for one in assembly.modules if isinstance(one, ModuleManifest)]
    catalogues = {one.code: one for each in manifests for one in each.column_catalogues}
    return [(one, catalogues[one.columns]) for each in manifests for one in each.lists]


def _filters(spec: ListSpec, catalogue: ColumnCatalogueSpec) -> FilterFormView:
    """As `draw_list` does for somebody with every right; no choice is read."""
    ctx = SimpleNamespace(can=lambda _right: True, audience=STAFF)
    without_choices = tuple(
        FilterSpec(one.key, one.label, one.common) for one in spec.filters
    )
    definition = list_definition(spec, catalogue, _text, can_see=lambda _right: True)
    form = list_view.filter_definition(
        SimpleNamespace(filters=without_choices),  # type: ignore[arg-type]
        ctx,  # type: ignore[arg-type]
        definition,
        _text,
        search_label="s",
        apply_label="a",
        clear_label="c",
    )
    return form.bind(base_url="/p", query=definition.build_query(search="", filters={}))


def test_every_list_draws_its_filters() -> None:
    lists = _lists()
    assert len(lists) > 400
    crowded = [spec for spec, _ in lists if sum(f.common for f in spec.filters) > 3]
    assert crowded, "no list has more common filters than the row holds"
    for spec, catalogue in lists:
        view = _filters(spec, catalogue)
        assert {one.key for one in view.fields} >= {one.key for one in spec.filters}


def test_the_first_common_filters_stay_on_the_row() -> None:
    """The others stand under More, none is lost."""
    spec, catalogue = next(
        (s, c) for s, c in _lists() if s.code == "accounting.account"
    )
    common = [one.key for one in spec.filters if one.common]
    assert len(common) > MAX_PRIMARY_CONTROLS
    drawn = [one.key for one in _filters(spec, catalogue).fields if one.primary]
    assert [one for one in drawn if one != "search"] == common[:MAX_PRIMARY_CONTROLS]


@pytest.mark.parametrize("name", sorted(PAGE_STATE))
def test_no_filter_takes_a_name_of_the_page_itself(name: str) -> None:
    with pytest.raises(ListSpecError, match="itself uses"):
        FilterSpec(name, LocalizedText("zz.name", "Name"))


def test_the_names_of_the_page_are_all_said() -> None:
    assert PAGE_STATE >= set(EXTRA_KEYS)


def test_a_column_named_as_the_page_keeps_its_filter() -> None:
    """`page` of a legal text is a column of the record; its filter has a name of
    its own, so that the second page of the list is still the second page."""
    spec, _ = next(one for one in _lists() if one[0].code == "customers.legal_version")
    keys = {one.key for one in spec.filters}
    assert "page_is" in keys and "page" not in keys
