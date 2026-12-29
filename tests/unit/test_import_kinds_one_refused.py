"""One record that cannot be imported says so and leaves the others working."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_imports import definitions, kinds
from dotmac_imports.contracts import UnknownImportKind


def _data(code: str) -> SimpleNamespace:
    said = SimpleNamespace(
        numbered=False,
        import_right=f"zz.{code}.import",
        from_file="",
        never_from_file="",
    )
    spec = SimpleNamespace(actions=[SimpleNamespace(code="create")])
    resource = SimpleNamespace(
        code=code,
        model=SimpleNamespace(__kind__=said),
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
        lines=(),
    )
    return SimpleNamespace(code=code, reader=SimpleNamespace(resource=resource))


@pytest.fixture
def two(monkeypatch: pytest.MonkeyPatch) -> None:
    def made(resource, data, mine=()):
        if resource.code == "zz_year":
            raise KeyError("create")
        return SimpleNamespace(code=resource.code)

    monkeypatch.setattr(
        definitions,
        "installed_datasets",
        lambda: (_data("zz_year"), _data("zz_payee")),
    )
    monkeypatch.setattr(definitions, "kind_of_resource", made)
    monkeypatch.setattr(kinds, "active_contributions", lambda point: ())


def test_the_others_stay_and_the_refused_one_is_said(two: None) -> None:
    refused: dict[str, str] = {}
    assert [k.code for k in kinds.all_kinds(refused)] == ["zz_payee"]
    assert "create" in refused["zz_year"]
    with pytest.raises(UnknownImportKind, match="cannot be imported"):
        kinds.get_kind("zz_year")


@pytest.mark.parametrize(
    ("cell", "value"),
    [("NGN", "NGN"), ("naira", "NGN"), ("Shared", None), ("zz", None)],
)
def test_a_cell_names_one_choice_by_value_or_name(cell: str, value: str | None) -> None:
    offered = (("NGN", "Naira"), ("a", "Shared"), ("b", "Shared"))
    assert definitions.chosen(cell, offered) == value
