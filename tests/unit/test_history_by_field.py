"""What a line of history says of each field follows the record's own page: on
the History page, one entry, the record's section and the file.

Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_settings_admin import history

_TABLE = "zz.records"


def _column(name: str, *, permission: str = "", private: bool = False) -> object:
    return SimpleNamespace(name=name, permission=permission, private=private)


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> None:
    columns = (
        _column("name"),
        _column("secret", private=True),
        _column("salary", permission="zz.records.salary"),
    )
    resource = SimpleNamespace(
        model=SimpleNamespace(__table__=SimpleNamespace(fullname=_TABLE)),
        data=SimpleNamespace(columns=columns),
    )
    monkeypatch.setattr(history, "all_resources", lambda: (resource,))


def _reader(*rights: str) -> object:
    return SimpleNamespace(viewer=SimpleNamespace(holds=set(rights).__contains__))


def test_a_field_is_said_as_the_record_page_has_it(served: None) -> None:
    how = history._file_fields(_reader())(_TABLE)
    assert how("name") == history.SHOWN
    assert how("secret") == history.HIDDEN_VALUE
    # a column the record's page and list don't have
    assert how("stored_only") == history.HIDDEN_VALUE
    assert how("salary") == history.LEFT_OUT
    held = history._file_fields(_reader("zz.records.salary"))(_TABLE)
    assert held("salary") == history.SHOWN


def test_a_type_nothing_serves_is_closed_in_the_section_only(served: None) -> None:
    assert history._file_fields(_reader())("nobody.serves") is None
    closed = history._file_fields(_reader(), closed=True)("nobody.serves")
    assert closed("name") == history.HIDDEN_VALUE


def test_a_left_out_field_is_not_named_and_a_closed_one_says_changed(
    served: None,
) -> None:
    said = history.changes_text(
        _TABLE,
        {
            "changes": [
                {"field": "name", "old": "Bo", "new": "Al"},
                {"field": "salary", "old": "111111", "new": "222222"},
                {"field": "stored_only", "old": "333333", "new": "444444"},
            ]
        },
        masked="changed",
        field=history._file_fields(_reader())(_TABLE),
    )
    assert "name: Bo → Al" in said and "stored_only: changed" in said
    assert "salary" not in said
    for value in ("111111", "222222", "333333", "444444"):
        assert value not in said
